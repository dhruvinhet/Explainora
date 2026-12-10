import { useEffect, useState } from 'react'
import { getPublicStats, type PublicStats } from '../lib/api'

let request: Promise<PublicStats | null> | null = null

function loadPublicStats() {
  // One request per page load, shared by every component that shows totals.
  request ??= getPublicStats()
    .then((stats) => (stats.explanations > 0 ? stats : null))
    .catch(() => {
      request = null
      return null
    })
  return request
}

/**
 * Real totals for the public site, or null while loading, when unavailable,
 * or before any video exists. Callers show nothing rather than a guess.
 */
export function usePublicStats() {
  const [stats, setStats] = useState<PublicStats | null>(null)

  useEffect(() => {
    let active = true
    void loadPublicStats().then((value) => {
      if (active) setStats(value)
    })
    return () => {
      active = false
    }
  }, [])

  return stats
}
