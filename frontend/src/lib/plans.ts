export const PLAN_NAMES = ['Free', 'Pro', 'Pro Ultra'] as const

export type PlanName = typeof PLAN_NAMES[number]
export type PaidPlan = Exclude<PlanName, 'Free'>

export const PLAN_DETAILS = {
  Free: { videos: 5, minutes: 2, price: 0 },
  Pro: { videos: 10, minutes: 4, price: 19 },
  'Pro Ultra': { videos: 20, minutes: 6, price: 39 },
} as const satisfies Record<PlanName, { videos: number; minutes: number; price: number }>

export function canUpgradeTo(current: PlanName, target: PaidPlan) {
  return PLAN_NAMES.indexOf(target) > PLAN_NAMES.indexOf(current)
}

export function checkoutPath(plan: PaidPlan) {
  return `/checkout?plan=${encodeURIComponent(plan)}`
}
