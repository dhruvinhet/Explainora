import { useState } from 'react'
import { Link, Navigate, useNavigate } from 'react-router-dom'
import { useAuthUser } from '../../lib/auth'
import { canUpgradeTo, checkoutPath, PLAN_DETAILS, type PlanName } from '../../lib/plans'
import styles from './Plans.module.css'

interface Plan {
  name: PlanName
  tag: string
  period: string
  description: string
  reset: string
  className: string
  stamp: string
  features: string[]
}

const plans: Plan[] = [
  {
    name: 'Free',
    tag: 'Starter',
    period: 'forever',
    description: 'A focused starting point for turning occasional questions into visual explanations.',
    reset: 'until plan reset',
    className: styles.free,
    stamp: 'Free',
    features: ['Standard video quality', 'Personal video library', 'Shareable exports'],
  },
  {
    name: 'Pro',
    tag: 'Popular',
    period: 'per month',
    description: 'More room to create, with priority processing and richer exports for regular use.',
    reset: 'until token reset',
    className: styles.pro,
    stamp: 'Popular',
    features: ['High-quality exports', 'Priority generation', 'Everything in Free'],
  },
  {
    name: 'Pro Ultra',
    tag: 'Maximum',
    period: 'per month',
    description: 'The highest-capacity plan for ambitious explainers and rapid creative workflows.',
    reset: 'until token reset',
    className: styles.ultra,
    stamp: 'Ultra',
    features: ['Premium video quality', 'Fastest render priority', 'Everything in Pro'],
  },
]

function CheckIcon() {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24">
      <path d="m5 12 4 4L19 6" fill="none" stroke="currentColor" strokeLinecap="square" strokeWidth="3" />
    </svg>
  )
}

function DotPattern() {
  const dots = [[10, 10], [30, 10], [50, 10], [70, 10], [20, 20], [40, 20], [60, 20], [10, 30], [30, 30], [50, 30], [70, 30]]
  return <svg aria-hidden="true" viewBox="0 0 80 40">{dots.map(([cx, cy]) => <circle cx={cx} cy={cy} fill="currentColor" key={`${cx}-${cy}`} r="3" />)}</svg>
}

export function Plans() {
  const user = useAuthUser()
  const navigate = useNavigate()
  const [notice, setNotice] = useState('')
  if (!user) return <Navigate replace to="/auth" />

  const choosePlan = (plan: PlanName) => {
    if (plan === user.plan) return
    if (plan !== 'Free' && canUpgradeTo(user.plan, plan)) {
      navigate(checkoutPath(plan))
      return
    }
    setNotice('Plan downgrades will be available through the verified billing portal once billing is configured.')
  }

  return (
    <div className={`shell ${styles.page}`}>
      <header className={styles.heading}>
        <span className="eyebrow">Simple, flexible pricing</span>
        <h1>Choose your plan.</h1>
        <p>Pick the video allowance that fits your ideas. Prices are placeholders while billing is being connected.</p>
      </header>

      <div aria-label="Available plans" className={styles.plansGrid}>
        {plans.map((plan) => {
          const current = user.plan === plan.name
          const { videos, minutes, price } = PLAN_DETAILS[plan.name]
          const features = [`Videos up to ${minutes} minutes`, `${videos} videos ${plan.reset}`, ...plan.features]
          return (
            <article className={`${styles.card} ${plan.className} ${current ? styles.current : ''}`} key={plan.name}>
              <div aria-hidden="true" className={styles.cardPatternGrid} />
              <div aria-hidden="true" className={styles.cardOverlayDots} />
              <div aria-hidden="true" className={styles.boldPattern}>
                <svg viewBox="0 0 100 100"><path d="M0,0 L100,0 L100,100 L0,100 Z" fill="none" stroke="currentColor" strokeDasharray="15 10" strokeWidth="10" /></svg>
              </div>

              <div className={styles.cardTitleArea}>
                <span>{plan.name}</span>
                <span className={styles.cardTag}>{current ? 'Current' : plan.tag}</span>
              </div>

              <div className={styles.cardBody}>
                <p className={styles.cardDescription}>{plan.description}</p>
                <div className={styles.allowance}><strong>{videos} videos</strong><span>{plan.reset}</span></div>
                <div className={styles.featureGrid}>
                  {features.map((feature) => <div className={styles.featureItem} key={feature}><span className={styles.featureIcon}><CheckIcon /></span><span>{feature}</span></div>)}
                </div>
                <div className={styles.cardActions}>
                  <div className={styles.price}><span>$</span>{price}<small>{plan.period}</small></div>
                  <button aria-pressed={current} className={styles.cardButton} disabled={current} onClick={() => choosePlan(plan.name)} type="button">{current ? 'Current plan' : `Choose ${plan.name}`}</button>
                </div>
              </div>

              <div aria-hidden="true" className={styles.dotsPattern}><DotPattern /></div>
              <div aria-hidden="true" className={styles.accentShape} />
              <div aria-hidden="true" className={styles.cornerSlice} />
              <div aria-hidden="true" className={styles.stamp}>{plan.stamp}</div>
            </article>
          )
        })}
      </div>

      <div aria-live="polite" className={styles.footerRow}>
        <Link to="/app/account">← Back to account</Link>
        <span>{notice || 'Cancel or change your plan at any time.'}</span>
      </div>
    </div>
  )
}
