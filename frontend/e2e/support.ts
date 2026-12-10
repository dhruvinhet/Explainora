import type { Page, Route } from '@playwright/test'

export const SAMPLE_MP4 = '/demo/noise-cancelling-headphones.mp4'
export const SAMPLE_POSTER = '/demo/noise-cancelling-headphones-poster.webp'
export const SAMPLE_PROMPT = 'How do noise-cancelling headphones work'

type Handler = (route: Route) => Promise<void> | void
/** An exact API path such as '/api/videos/v1' (any query string), or a predicate. */
type Matcher = string | ((url: URL) => boolean)

/** The demo-mode session the app uses when it is built without Supabase. */
export async function signIn(page: Page) {
  await page.addInitScript(() => {
    window.localStorage.setItem('simi-studio-user', JSON.stringify({
      id: 'e2e-user',
      name: 'E2E Tester',
      email: 'e2e@example.com',
      plan: 'Free',
      joinedAt: '2026-01-01T00:00:00.000Z',
    }))
  })
}

export function json(route: Route, body: unknown, status = 200) {
  return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })
}

/**
 * Stub the API. Anything not listed answers 404 so a test never depends on
 * a backend, and the public stats are unavailable unless a test sets them.
 */
export async function mockApi(page: Page, handlers: Array<[Matcher, Handler]>) {
  await page.route((url) => url.pathname.startsWith('/api/'), (route) => json(route, { error: 'Not stubbed in this test', code: 'not_found' }, 404))
  await page.route((url) => url.pathname.startsWith('/socket.io/'), (route) => route.abort())
  await page.route((url) => url.pathname === '/api/account/quota', (route) => json(route, { quota: null }))
  for (const [matcher, handler] of handlers) {
    await page.route(typeof matcher === 'string' ? (url) => url.pathname === matcher : matcher, handler)
  }
}

export function videoDetail(overrides: Record<string, unknown> = {}) {
  return {
    id: 'v1',
    title: 'How do noise-cancelling headphones work?',
    description: 'Sample',
    audience: 'beginner',
    durationSec: 30,
    style: 'clean-diagrams',
    coverage: [],
    coverageSceneMap: [],
    videoUrl: SAMPLE_MP4,
    posterUrl: SAMPLE_POSTER,
    captionsBurnedIn: false,
    visualWarnings: [],
    request: { prompt: SAMPLE_PROMPT, audience: 'beginner', style: 'clean-diagrams', durationSec: 30, sourceDocument: null },
    scenes: [
      { index: 0, title: 'Headphones cancel plane noise', narration: 'Planes are loud. Headphones help.', status: 'done', startSec: 0, durationSec: 8.88 },
      { index: 1, title: 'Phase-flip cancellation', narration: 'A flipped wave cancels the noise.', status: 'done', startSec: 8.88, durationSec: 11.2 },
      { index: 2, title: 'How it all works', narration: 'Microphones listen and the chip answers.', status: 'done', startSec: 20.08, durationSec: 9.92 },
    ],
    ...overrides,
  }
}

/** Width the document needs beyond the viewport (0 when nothing overflows). */
export function horizontalOverflow(page: Page) {
  return page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
}
