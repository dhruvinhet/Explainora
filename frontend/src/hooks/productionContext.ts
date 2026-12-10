import { createContext } from 'react'
import type { Job } from '../lib/types'
import type { TrackingIssue } from '../lib/api'

export interface ProductionContextValue {
  job: Job | null
  generating: boolean
  /** Set while the job's status cannot be refreshed; null when healthy. */
  trackingIssue: TrackingIssue | null
  setJob: (job: Job | null) => void
  trackJob: (jobId: string | null) => void
}

export const ProductionContext = createContext<ProductionContextValue | null>(null)
