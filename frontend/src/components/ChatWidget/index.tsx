import { useEffect, useLayoutEffect, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { askAboutScene, sendSupportMessage, type AccountQuota, type ChatAction, type ChatReply } from '../../lib/api'
import { EKO_SCENE_EVENT, type EkoSceneContext } from '../../lib/ekoScene'
import { isSupabaseConfigured, refreshAuthPlan, useAuthUser } from '../../lib/auth'
import { PLAN_DETAILS, type PlanName } from '../../lib/plans'
import { BookMascot } from './BookMascot'
import { PlanCards } from './PlanCards'
import { VideoDraftCard } from './VideoDraftCard'
import { suggestedFollowUps } from './followUps'
import styles from './ChatWidget.module.css'

const botName = 'Eko'

const actions: Record<ChatAction, { label: string; to: string }> = {
  sign_up: { label: 'Create an account', to: '/auth?mode=signup' },
  sign_in: { label: 'Sign in', to: '/auth' },
  reset_password: { label: 'Forgot password', to: '/auth/forgot' },
  account: { label: 'My account', to: '/app/account' },
  plans: { label: 'Compare plans', to: '/app/plans' },
  studio: { label: 'Open the studio', to: '/app' },
  library: { label: 'My videos', to: '/app/videos' },
  refund: { label: 'Refund policy', to: '/refunds' },
  support: { label: 'Contact support', to: '/support' },
}

type PlanUsage = { userId: string; plan: PlanName; quota: AccountQuota }
type Message = { role: 'user'; text: string } | { role: 'assistant'; answer: ChatReply; question: string; usage?: PlanUsage | null; scene?: boolean }

function CloseIcon() {
  return (
    <svg aria-hidden="true" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round">
      <path d="m6 6 12 12M18 6 6 18" />
    </svg>
  )
}

function SuggestedQuestions({ questions, onAsk, pending, label }: {
  questions: readonly string[]
  onAsk: (question: string) => void
  pending: boolean
  label: string
}) {
  return (
    <div aria-label={label} className={styles.suggestions} role="group">
      {questions.map((question) => (
        <button disabled={pending} key={question} onClick={() => onAsk(question)} type="button">{question}</button>
      ))}
    </div>
  )
}

function ChatAnswer({ answer, currentPlan, quota, question, pending, onAsk, onNavigate }: {
  answer: ChatReply
  currentPlan?: PlanName
  quota?: AccountQuota
  question: string
  pending: boolean
  onAsk: (question: string) => void
  onNavigate: () => void
}) {
  const comparison = answer.topic === 'plans' || answer.topic === 'change_plan'
  const drafting = answer.topic === 'video_draft'
  const showCurrentPlan = answer.topic === 'current_plan' && currentPlan
  const details = showCurrentPlan ? PLAN_DETAILS[showCurrentPlan] : null
  const resetDate = quota?.resetsAt && new Intl.DateTimeFormat(undefined, { dateStyle: 'medium' }).format(new Date(quota.resetsAt))

  return (
    <>
      <div className={`${styles.assistantMessage} ${comparison || drafting ? styles.planMessage : ''}`}>
        <p><span className={styles.srOnly}>{botName}: </span>{showCurrentPlan ? <>You’re on <strong>{showCurrentPlan}</strong>.</> : answer.reply}</p>
        {details && <p className={styles.planLimits}>{quota?.limit ?? details.videos} videos · Up to {details.minutes} min each</p>}
        {details && quota && (
          <dl className={styles.quotaDetails}>
            <div><dt>Videos remaining</dt><dd>{quota.remaining} of {quota.limit}</dd></div>
            <div><dt>Next reset</dt><dd>{resetDate ? <time dateTime={quota.resetsAt ?? undefined}>{resetDate}</time> : 'The date is set when you start your next video'}</dd></div>
          </dl>
        )}
        {details && !isSupabaseConfigured && <p className={styles.planLimits}>The demo doesn’t track video usage or reset dates.</p>}
        {comparison && <PlanCards currentPlan={currentPlan} onNavigate={onNavigate} />}
        {drafting && <VideoDraftCard maxDuration={PLAN_DETAILS[currentPlan ?? 'Free'].minutes} onNavigate={onNavigate} subject={answer.draftSubject} />}
        {answer.actions.length > 0 && <div className={styles.actions}>
          {answer.actions.map((action) => {
            const label = action === 'account' && answer.topic === 'current_plan' && !currentPlan
              ? 'Sign in'
              : actions[action].label
            return <Link key={action} onClick={onNavigate} to={actions[action].to}>{label} <span aria-hidden="true">↗</span></Link>
          })}
        </div>}
      </div>
      <div className={styles.followUps}>
        <p className={styles.followUpsLabel}>Ask next</p>
        <SuggestedQuestions label="Suggested follow-up questions" onAsk={onAsk} pending={pending} questions={suggestedFollowUps(answer.topic, question)} />
      </div>
    </>
  )
}

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])'

/**
 * Mounted once per signed-in identity (App keys it by user), so a
 * conversation never survives sign-out or a switch to another account.
 */
export function ChatWidget() {
  const { pathname } = useLocation()
  const user = useAuthUser()
  const quickQuestions = ['Help me make a video', user ? 'What is my plan?' : 'How do I sign up?', 'Which plan should I choose?']
  // The panel belongs to the page it was opened on, so navigating closes it.
  const [openedOn, setOpenedOn] = useState<string | null>(null)
  const open = openedOn === pathname
  const [draft, setDraft] = useState('')
  const [messages, setMessages] = useState<Message[]>([])
  const [pending, setPending] = useState(false)
  const widgetRef = useRef<HTMLElement>(null)
  const panelRef = useRef<HTMLElement>(null)
  const launcherRef = useRef<HTMLButtonElement>(null)
  const logRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  // "Ask about this scene" on a video page: questions go to the video tutor
  // with that scene as context until the chip is cleared.
  const [sceneContext, setSceneContext] = useState<EkoSceneContext | null>(null)

  useEffect(() => {
    const onAskScene = (event: Event) => {
      const detail = (event as CustomEvent<EkoSceneContext>).detail
      if (!detail?.videoId) return
      setSceneContext(detail)
      setOpenedOn(pathname)
      window.setTimeout(() => inputRef.current?.focus({ preventScroll: true }), 50)
    }
    window.addEventListener(EKO_SCENE_EVENT, onAskScene)
    return () => window.removeEventListener(EKO_SCENE_EVENT, onAskScene)
  }, [pathname])

  useEffect(() => {
    if (sceneContext && !pathname.includes(sceneContext.videoId)) setSceneContext(null)
  }, [pathname, sceneContext])

  useLayoutEffect(() => {
    const panel = panelRef.current
    if (!panel) return

    panel.inert = !open
    if (open) panel.focus({ preventScroll: true })
  }, [open])

  useEffect(() => {
    const log = logRef.current
    if (open && log) log.scrollTop = log.scrollHeight
  }, [messages, open, pending])

  useEffect(() => {
    if (!open) return
    const onKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return
      setOpenedOn(null)
      launcherRef.current?.focus({ preventScroll: true })
    }
    const onPointerDown = (event: PointerEvent) => {
      if (!widgetRef.current?.contains(event.target as Node)) setOpenedOn(null)
    }
    document.addEventListener('keydown', onKeyDown)
    document.addEventListener('pointerdown', onPointerDown)
    return () => {
      document.removeEventListener('keydown', onKeyDown)
      document.removeEventListener('pointerdown', onPointerDown)
    }
  }, [open])

  function closeChat() {
    setOpenedOn(null)
    launcherRef.current?.focus({ preventScroll: true })
  }

  // Keep Tab and Shift+Tab inside the open panel; the in-panel close button
  // and Escape are the ways out.
  function trapFocus(event: KeyboardEvent<HTMLElement>) {
    if (event.key !== 'Tab' || !panelRef.current) return
    const focusable = Array.from(panelRef.current.querySelectorAll<HTMLElement>(FOCUSABLE))
    if (focusable.length === 0) return
    const first = focusable[0]
    const last = focusable[focusable.length - 1]
    const active = document.activeElement
    if (event.shiftKey && (active === first || active === panelRef.current)) {
      event.preventDefault()
      last.focus()
    } else if (!event.shiftKey && active === last) {
      event.preventDefault()
      first.focus()
    }
  }

  async function askScene(question: string, context: EkoSceneContext) {
    setMessages((current) => [...current, { role: 'user', text: question }])
    setDraft('')
    setPending(true)
    try {
      const { reply } = await askAboutScene(context.videoId, context.sceneIndex, question)
      setMessages((current) => [...current, { role: 'assistant', answer: { topic: null, reply, actions: [] }, question, scene: true }])
    } catch (reason) {
      const reply = reason instanceof Error && reason.message ? reason.message : 'I couldn’t answer that just now. Try again in a moment.'
      setMessages((current) => [...current, { role: 'assistant', answer: { topic: null, reply, actions: [] }, question, scene: true }])
    } finally {
      setPending(false)
    }
  }

  async function send(text: string, followUpTopic?: string | null) {
    const question = text.trim()
    if (!question || pending) return
    if (sceneContext) {
      await askScene(question, sceneContext)
      return
    }
    const previous = [...messages].reverse().find((message) => message.role === 'assistant' && message.answer.topic)
    const context = followUpTopic !== undefined ? followUpTopic : previous?.role === 'assistant' ? previous.answer.topic : null
    setMessages((current) => [...current, { role: 'user', text: question }])
    setDraft('')
    setPending(true)
    try {
      let answer = await sendSupportMessage(question, context)
      let usage: PlanUsage | null = null
      if (answer.topic === 'current_plan') {
        try {
          usage = await refreshAuthPlan()
        } catch {
          answer = { topic: null, reply: 'I couldn’t pull up your plan just now. Try again or check My account.', actions: ['account'] }
        }
      }
      setMessages((current) => [...current, { role: 'assistant', answer, question, usage }])
    } catch {
      setMessages((current) => [...current, {
        role: 'assistant',
        answer: { topic: null, reply: 'Something went wrong. Give it another try, or reach out to Support.', actions: ['support'] },
        question,
      }])
    } finally {
      setPending(false)
    }
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    void send(draft)
  }

  return (
    <aside aria-label="Explainora support" className={`${styles.widget} ${pathname === '/' ? styles.aboveDock : ''}`} ref={widgetRef}>
      <section aria-hidden={!open} aria-labelledby="support-chat-title" aria-modal={open} className={`${styles.panel} ${open ? styles.panelOpen : ''}`} id="support-chat" onKeyDown={trapFocus} ref={panelRef} role="dialog" tabIndex={-1}>
        <header className={styles.header}>
          <span className={styles.mark}><BookMascot /></span>
          <h2 id="support-chat-title">{botName} is here to help</h2>
          <button aria-label="Close help chat" className={styles.close} onClick={closeChat} type="button"><CloseIcon /></button>
        </header>
        <div aria-label="Chat messages" className={styles.log} ref={logRef} role="log" tabIndex={0}>
          <p className={styles.assistantMessage}>Hi, I’m {botName}. What can I help you with?</p>
          {messages.length === 0 && (
            <SuggestedQuestions label="Suggested questions" onAsk={(question) => void send(question)} pending={pending} questions={quickQuestions} />
          )}
          {messages.map((message, index) => message.role === 'user' ? (
            <p className={styles.userMessage} key={index}><span className={styles.srOnly}>You: </span>{message.text}</p>
          ) : message.scene ? (
            <p className={styles.assistantMessage} key={index}><span className={styles.srOnly}>{botName}: </span>{message.answer.reply}</p>
          ) : (
            <ChatAnswer
              answer={message.answer}
              currentPlan={user?.plan}
              key={index}
              onAsk={(question) => void send(question, message.answer.topic)}
              onNavigate={closeChat}
              pending={pending}
              question={message.question}
              quota={message.usage?.userId === user?.id && message.usage?.plan === user?.plan ? message.usage?.quota : undefined}
            />
          ))}
          {pending && <p className={styles.status}>Looking that up…</p>}
        </div>
        <form className={styles.composer} onSubmit={handleSubmit}>
          {sceneContext && (
            <p className={styles.sceneChip} data-testid="eko-scene-context">
              <span>About scene {sceneContext.sceneIndex + 1}: {sceneContext.sceneTitle}</span>
              <button aria-label="Stop asking about this scene" onClick={() => setSceneContext(null)} type="button">×</button>
            </p>
          )}
          <div className={styles.inputRow}>
            <input aria-describedby="support-chat-note" aria-label="Your question" autoComplete="off" maxLength={500} onChange={(event) => setDraft(event.target.value)} placeholder={sceneContext ? 'Ask about this scene…' : 'Ask about Explainora…'} ref={inputRef} value={draft} />
            <button disabled={pending || !draft.trim()} type="submit">Send</button>
          </div>
          <p id="support-chat-note">Keep passwords and payment details out of chat.</p>
        </form>
      </section>
      <button aria-controls="support-chat" aria-expanded={open} aria-label={open ? 'Close help chat' : 'Open help chat'} className={styles.launcher} onClick={open ? closeChat : () => setOpenedOn(pathname)} ref={launcherRef} type="button">
        {open ? <CloseIcon /> : <BookMascot />}
      </button>
    </aside>
  )
}
