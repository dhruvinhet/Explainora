import { expect, test } from '@playwright/test'
import { SAMPLE_POSTER, json, mockApi, signIn, videoDetail } from './support'

const answer = {
  title: 'Why tides happen',
  direct_answer: 'The Moon’s gravity pulls the ocean into two bulges, and Earth turns through them twice a day.',
  steps: [{ heading: 'The Moon pulls', explanation: 'Gravity is stronger on the near side.' }],
  takeaways: ['Two bulges mean two high tides a day.'],
}

const storyboard = {
  title: 'Why tides happen',
  budget: { scene_words_range: [5, 60] },
  scenes: [
    { index: 0, title: 'The short answer', narration: 'The Moon pulls the ocean into two bulges every day.', template: 'keyterm' },
    { index: 1, title: 'Two bulges', narration: 'One bulge faces the Moon and one faces away from it.', template: 'process' },
  ],
}

function job(id: string, overrides: Record<string, unknown> = {}) {
  return {
    job_id: id, prompt: 'How do tides work?', audience: 'beginner', style: 'clean-diagrams',
    target_duration_seconds: 60, status: 'running', progress: 12, elapsed_sec: 6, stage: 'review',
    detail: 'Review the script', scenes: storyboard.scenes.map((scene) => ({ ...scene, status: 'pending' })),
    script: { answer, storyboard, awaiting_review: true, review_deadline: '2030-01-01T10:00:00Z' },
    review_submitted: false,
    ...overrides,
  }
}

test('the answer and script appear first and an edited script can be approved', async ({ page }) => {
  await signIn(page)
  const approvals: unknown[] = []
  await mockApi(page, [
    ['/api/jobs/review-job', (route) => json(route, job('review-job', { review_submitted: approvals.length > 0 }))],
    ['/api/jobs/review-job/script', (route) => {
      approvals.push(route.request().postDataJSON())
      return json(route, { approved: true })
    }],
  ])
  await page.goto('/app/create?job=review-job')
  const panel = page.getByTestId('script-panel')
  await expect(panel.getByText(answer.direct_answer)).toBeVisible()
  const title = panel.getByRole('textbox', { name: 'Scene 2 title' })
  await title.fill('One bulge on each side')
  await panel.getByRole('button', { name: 'Approve and render' }).click()
  await expect(panel.getByRole('status')).toContainText('Approved')
  expect(approvals).toEqual([{ edits: { scenes: [{ index: 1, title: 'One bulge on each side', narration: storyboard.scenes[1].narration }] } }])
})

test('scenes appear in Studio one by one as they are rendered', async ({ page }) => {
  await signIn(page)
  let polls = 0
  await mockApi(page, [
    ['/api/jobs/live-job', (route) => {
      polls += 1
      const done = polls < 2 ? 1 : 2
      return json(route, job('live-job', {
        stage: 'rendering', progress: 40 + 25 * done,
        script: { answer, storyboard, awaiting_review: false },
        scenes: storyboard.scenes.map((scene, index) => ({
          ...scene,
          status: index < done ? 'done' : 'active',
          ...(index < done ? { image_url: SAMPLE_POSTER } : {}),
        })),
      }))
    }],
  ])
  await page.goto('/app/create?job=live-job')
  await expect(page.getByText('1/2', { exact: true })).toBeVisible()
  await expect(page.getByText('2/2', { exact: true })).toBeVisible({ timeout: 10_000 })
  await expect(page.getByTestId('script-panel').getByText('Two bulges', { exact: true })).toBeVisible()
})

const transcript = [
  { scene_index: 0, title: 'Headphones cancel plane noise', start_seconds: 0, duration_seconds: 8.88,
    words: [{ w: 'Planes', s: 0.2, e: 0.6 }, { w: 'are', s: 0.6, e: 0.8 }, { w: 'loud.', s: 0.8, e: 1.3 }], lines: [[0, 3]] },
  { scene_index: 1, title: 'Phase-flip cancellation', start_seconds: 8.88, duration_seconds: 11.2,
    words: [{ w: 'A', s: 9.1, e: 9.2 }, { w: 'flipped', s: 9.2, e: 9.7 }, { w: 'wave', s: 9.7, e: 10.1 }, { w: 'cancels.', s: 10.1, e: 10.8 }], lines: [[0, 4]] },
]

function interactive(overrides: Record<string, unknown> = {}) {
  return videoDetail({
    interactive: true,
    answer: { title: 'Headphones', directAnswer: 'They add an opposite wave.', markdown: '## Headphones\nThey add an opposite wave.' },
    takeaways: ['A flipped wave cancels noise.'],
    transcript,
    sceneRedo: { limit: 3 },
    sceneRedosUsed: 0,
    feedback: null,
    ...overrides,
  })
}

test('the transcript seeks the video and captions use the word timings', async ({ page }) => {
  await signIn(page)
  await mockApi(page, [['/api/videos/v1', (route) => json(route, interactive())]])
  await page.goto('/app/videos/v1')
  await expect(page.getByRole('heading', { name: 'Key takeaways' })).toBeVisible()
  await expect(page.getByText('A flipped wave cancels noise.')).toBeVisible()
  const player = page.getByTestId('video-player')
  await expect.poll(() => player.evaluate((video: HTMLVideoElement) => video.readyState)).toBeGreaterThan(0)
  await page.getByRole('button', { name: 'Play from 0:09' }).click()
  await expect.poll(() => player.evaluate((video: HTMLVideoElement) => video.currentTime)).toBeGreaterThan(9)
  const cues = await player.evaluate(async (video: HTMLVideoElement) => {
    const track = video.textTracks[0]
    track.mode = 'hidden'
    for (let i = 0; i < 40 && !(track.cues?.length); i += 1) await new Promise((resolve) => setTimeout(resolve, 50))
    return Array.from(track.cues ?? []).map((cue) => [Number(cue.startTime.toFixed(2)), (cue as VTTCue).text])
  })
  expect(cues).toEqual([[0.2, 'Planes are loud.'], [9.1, 'A flipped wave cancels.']])
})

test('explain this part simpler re-renders only that scene and swaps in the new video', async ({ page }) => {
  await signIn(page)
  let redone = false
  let detailCalls = 0
  await mockApi(page, [
    ['/api/videos/v1', (route) => {
      detailCalls += 1
      return json(route, interactive(redone ? { sceneRedosUsed: 1, title: 'Updated video' } : {}))
    }],
    ['/api/videos/v1/scenes/0/simplify', (route) => json(route, { redo: { id: 'r1', scene_index: 0, status: 'queued' }, remaining: 2 }, 202)],
    ['/api/videos/v1/redos', (route) => {
      redone = true
      return json(route, { redos: [{ id: 'r1', scene_index: 0, status: 'completed' }], limit: 3 })
    }],
  ])
  await page.goto('/app/videos/v1')
  const tools = page.getByTestId('scene-tools')
  await tools.getByRole('button', { name: 'Explain this part simpler' }).click()
  await expect(tools.getByText('2 of 3 redos left')).toBeVisible()
  await expect(tools.getByRole('status')).toContainText('re-explained more simply', { timeout: 10_000 })
  await expect(page.getByRole('heading', { name: 'Updated video' })).toBeVisible()
  expect(detailCalls).toBe(2)
})

test('ask about this scene opens Eko with the scene as context', async ({ page }) => {
  await signIn(page)
  const asked: unknown[] = []
  await mockApi(page, [
    ['/api/videos/v1', (route) => json(route, interactive())],
    ['/api/videos/v1/ask', (route) => {
      asked.push(route.request().postDataJSON())
      return json(route, { reply: 'The chip makes an opposite wave.', scene_index: 0 })
    }],
  ])
  await page.goto('/app/videos/v1')
  await page.getByTestId('scene-tools').getByRole('button', { name: 'Ask about this scene' }).click()
  await expect(page.getByTestId('eko-scene-context')).toContainText('About scene 1')
  await page.getByRole('textbox', { name: 'Your question' }).fill('What makes the wave?')
  await page.getByRole('button', { name: 'Send' }).click()
  await expect(page.getByText('The chip makes an opposite wave.')).toBeVisible()
  expect(asked).toEqual([{ scene_index: 0, question: 'What makes the wave?' }])
})

test('thumbs down with a note is saved as feedback', async ({ page }) => {
  await signIn(page)
  const sent: unknown[] = []
  await mockApi(page, [
    ['/api/videos/v1', (route) => json(route, interactive())],
    ['/api/videos/v1/feedback', (route) => {
      sent.push(route.request().postDataJSON())
      return json(route, { rating: -1, unclear: 'Scene 2 was fast' })
    }],
  ])
  await page.goto('/app/videos/v1')
  await page.getByRole('button', { name: '👎 Not really' }).click()
  await page.getByLabel('What was unclear? (optional)').fill('Scene 2 was fast')
  await page.getByRole('button', { name: 'Send feedback' }).click()
  await expect(page.getByText('Thanks — your feedback was saved.')).toBeVisible()
  expect(sent).toEqual([{ rating: -1, unclear: 'Scene 2 was fast' }])
})

test('the admin feedback page lists feedback and hides itself from non-admins', async ({ page }) => {
  await signIn(page)
  await mockApi(page, [['/api/admin/feedback', (route) => json(route, {
    summary: { total: 2, up: 1, down: 1, withNotes: 1 },
    items: [
      { videoId: 'v1', title: 'Tides', audience: 'beginner', rating: -1, unclear: 'Too fast', updatedAt: '2026-12-10T08:00:00Z' },
      { videoId: 'v2', title: 'HTTPS', audience: 'developer', rating: 1, unclear: null, updatedAt: '2026-12-10T07:00:00Z' },
    ],
  })]])
  await page.goto('/app/admin/feedback')
  await expect(page.getByRole('cell', { name: 'Too fast' })).toBeVisible()
  await expect(page.getByText('50%')).toBeVisible()
})

test('non-admins see that the feedback page is not available', async ({ page }) => {
  await signIn(page)
  await mockApi(page, [])
  await page.goto('/app/admin/feedback')
  await expect(page.getByRole('alert')).toHaveText('This page is not available.')
})
