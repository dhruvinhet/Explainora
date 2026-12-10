import { expect, test } from '@playwright/test'
import { json, mockApi, signIn } from './support'

function rawJob(id: string, overrides: Record<string, unknown> = {}) {
  return {
    job_id: id,
    prompt: 'How do tides work?',
    audience: 'beginner',
    style: 'clean-diagrams',
    target_duration_seconds: 120,
    status: 'running',
    progress: 40,
    elapsed_sec: 30,
    stage: 'rendering',
    detail: 'Rendering scene 2',
    scenes: [
      { index: 0, title: 'The Moon pulls the ocean', narration: 'Gravity pulls water.', status: 'done' },
      { index: 1, title: 'Two bulges', narration: 'There are two bulges.', status: 'active' },
    ],
    ...overrides,
  }
}

test('retry re-runs the failed job on the server and tracks the new one', async ({ page }) => {
  await signIn(page)
  const retried: string[] = []
  await mockApi(page, [
    ['/api/jobs/failed-job', (route) => json(route, rawJob('failed-job', { status: 'error', error: 'The renderer stopped unexpectedly.' }))],
    ['/api/jobs/failed-job/retry', (route) => {
      retried.push(route.request().method())
      return json(route, { job_id: 'new-job' }, 202)
    }],
    ['/api/jobs/new-job', (route) => json(route, rawJob('new-job'))],
  ])
  await page.goto('/app/create?job=failed-job')
  await expect(page.getByRole('alert')).toContainText('The renderer stopped unexpectedly.')
  await page.getByRole('button', { name: 'Retry generation' }).click()
  await expect(page).toHaveURL(/job=new-job/)
  expect(retried).toEqual(['POST'])
  await expect(page.getByRole('alert')).toHaveCount(0)
})

test('a temporary status failure shows reconnecting and keeps tracking the render', async ({ page }) => {
  await signIn(page)
  let polls = 0
  await mockApi(page, [
    ['/api/jobs/live-job', (route) => {
      polls += 1
      return polls === 2
        ? json(route, { error: 'Status temporarily unavailable', code: 'unavailable' }, 503)
        : json(route, rawJob('live-job'))
    }],
  ])
  await page.goto('/app/create?job=live-job')
  await expect(page.getByRole('status').filter({ hasText: 'Reconnecting to your render' })).toBeVisible({ timeout: 10_000 })
  await expect(page.getByRole('status').filter({ hasText: 'Reconnecting to your render' })).toBeHidden({ timeout: 10_000 })
  await expect(page.getByText('Generation couldn’t continue.')).toHaveCount(0)
  expect(polls).toBeGreaterThanOrEqual(3)
})

test('checkout stays visibly unavailable while billing is not configured', async ({ page }) => {
  await signIn(page)
  await mockApi(page, [
    ['/api/billing/checkout', (route) => json(route, {
      error: 'Secure billing is not configured yet. No plan change was made.',
      code: 'billing_not_configured',
    }, 503)],
  ])
  await page.goto('/checkout?plan=Pro')
  await page.getByRole('button', { name: /Continue/ }).click()
  await expect(page.getByRole('alert')).toContainText('Secure billing is not configured yet. No plan change was made.')
  await expect(page).toHaveURL(/\/checkout/)
})
