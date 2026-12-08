import { Link } from 'react-router-dom'
import { canUpgradeTo, checkoutPath, PLAN_DETAILS, PLAN_NAMES, type PlanName } from '../../lib/plans'
import styles from './ChatWidget.module.css'

export function PlanCards({ currentPlan, onNavigate }: { currentPlan?: PlanName; onNavigate: () => void }) {
  return (
    <ul aria-label="Plan comparison" className={styles.planCards}>
      {PLAN_NAMES.map((plan) => {
        const { videos, minutes } = PLAN_DETAILS[plan]
        const isCurrent = currentPlan === plan
        const upgrade = plan !== 'Free' && (!currentPlan || canUpgradeTo(currentPlan, plan)) ? checkoutPath(plan) : null

        return (
          <li className={styles.planCard} data-current={isCurrent || undefined} key={plan}>
            <h3>{plan}</h3>
            <p><strong>{videos} videos</strong><br />{minutes} min per video</p>
            {isCurrent && <span className={styles.currentPlan}>Current</span>}
            {upgrade && <Link aria-label={`Upgrade to ${plan}`} className={styles.planUpgrade} onClick={onNavigate} to={upgrade}>Upgrade</Link>}
          </li>
        )
      })}
    </ul>
  )
}
