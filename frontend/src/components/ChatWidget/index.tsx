import { useEffect, useLayoutEffect, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { sendSupportMessage, type AccountQuota, type ChatAction, type ChatReply } from '../../lib/api'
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
type Message = { role: 'user'; text: string } | { role: 'assistant'; answer: ChatReply; question: string; usage?: PlanUsage | null }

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

export function ChatWidget() {
  const { pathname } = useLocation()
  const user = useAuthUser()
  const quickQuestions = ['Help me make a video', user ? 'What is my plan?' : 'How do I sign up?', 'Which plan should I choose?']
  const [open, setOpen] = useState(false)
  const [draft, setDraft] = useState('')
  const [messages, setMessages] = useState<Message[]>([])
  const [pending, setPending] = useState(false)
  const panelRef = useRef<HTMLElement>(null)
  const launcherRef = useRef<HTMLButtonElement>(null)
  const logRef = useRef<HTMLDivElement>(null)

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

  function closeChat() {
    setOpen(false)
    launcherRef.current?.focus({ preventScroll: true })
  }

  function handleEscape(event: KeyboardEvent) {
    if (open && event.key === 'Escape') {
      event.stopPropagation()
      closeChat()
    }
  }

  async function send(text: string, followUpTopic?: string | null) {
    const question = text.trim()
    if (!question || pending) return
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
    <aside aria-label="Explainora support" className={`${styles.widget} ${pathname === '/' ? styles.aboveDock : ''}`} onKeyDown={handleEscape}>
      <section aria-hidden={!open} aria-labelledby="support-chat-title" className={`${styles.panel} ${open ? styles.panelOpen : ''}`} id="support-chat" ref={panelRef} role="dialog" tabIndex={-1}>
        <header className={styles.header}>
          <span className={styles.mark}><BookMascot /></span>
          <h2 id="support-chat-title">{botName} is here to help</h2>
        </header>
        <div aria-label="Chat messages" className={styles.log} ref={logRef} role="log" tabIndex={0}>
          <p className={styles.assistantMessage}>Hi, I’m {botName}. What can I help you with?</p>
          {messages.length === 0 && (
            <SuggestedQuestions label="Suggested questions" onAsk={(question) => void send(question)} pending={pending} questions={quickQuestions} />
          )}
          {messages.map((message, index) => message.role === 'user' ? (
            <p className={styles.userMessage} key={index}><span className={styles.srOnly}>You: </span>{message.text}</p>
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
          <div className={styles.inputRow}>
            <input aria-describedby="support-chat-note" aria-label="Your question" autoComplete="off" maxLength={500} onChange={(event) => setDraft(event.target.value)} placeholder="Ask about Explainora…" value={draft} />
            <button disabled={pending || !draft.trim()} type="submit">Send</button>
          </div>
          <p id="support-chat-note">Keep passwords and payment details out of chat.</p>
        </form>
      </section>
      <button aria-controls="support-chat" aria-expanded={open} aria-label={open ? 'Close help chat' : 'Open help chat'} className={styles.launcher} onClick={open ? closeChat : () => setOpen(true)} ref={launcherRef} type="button">
        {open ? <CloseIcon /> : <BookMascot />}
      </button>
    </aside>
  )
}
