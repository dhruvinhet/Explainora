import { expect, test } from '@playwright/test'
import { SAMPLE_MP4, SAMPLE_PROMPT, json, mockApi, signIn, videoDetail } from './support'

async function playedSeconds(page: import('@playwright/test').Page, selector: string) {
  return page.locator(selector).evaluate((video: HTMLVideoElement) => video.currentTime)
}

test('the landing demo plays the video that matches its question', async ({ page }) => {
  await mockApi(page, [])
  await page.goto('/')
  await page.getByRole('button', { name: /Watch a 30s demo/ }).click()
  const dialog = page.getByRole('dialog', { name: `${SAMPLE_PROMPT}?` })
  await expect(dialog).toBeVisible()
  const video = dialog.getByTestId('sample-video')
  await expect(video).toHaveAttribute('src', SAMPLE_MP4)
  await video.evaluate((element: HTMLVideoElement) => { element.muted = true; return element.play() })
  await expect.poll(() => playedSeconds(page, '[data-testid="sample-video"]')).toBeGreaterThan(0.3)
  await dialog.getByRole('button', { name: 'Close sample video' }).click()
  await expect(dialog).toBeHidden()
})

test('example cards open Studio with the question filled in instead of a fake video', async ({ page }) => {
  await signIn(page)
  await mockApi(page, [])
  await page.goto('/')
  const card = page.getByRole('link', { name: /Try this question in Studio: How does a compiler understand code\?/ })
  await card.scrollIntoViewIfNeeded()
  await card.click()
  await expect(page).toHaveURL(/\/app\?prompt=/)
  await expect(page.locator('textarea')).toHaveValue('How does a compiler understand code?')
})

test('a video plays even when the library request fails, with measured chapters and speed', async ({ page }) => {
  await signIn(page)
  await mockApi(page, [
    ['/api/videos', (route) => json(route, { error: 'Video library is temporarily unavailable' }, 503)],
    ['/api/videos/v1', (route) => json(route, videoDetail())],
  ])
  await page.goto('/app/videos/v1')
  const player = page.getByTestId('video-player')
  await expect(player).toBeVisible()
  await expect(page.getByText('Video library is temporarily unavailable')).toHaveCount(0)

  await page.getByRole('button', { name: /^Seek to scene 2 at 0:08/ }).click()
  await expect.poll(() => playedSeconds(page, '[data-testid="video-player"]')).toBeCloseTo(8.88, 1)

  await page.getByRole('button', { name: /^Playback speed 1×/ }).click()
  await expect.poll(() => player.evaluate((video: HTMLVideoElement) => video.playbackRate)).toBe(1.25)

  await page.getByRole('button', { name: 'Show captions' }).click()
  await expect.poll(() => player.evaluate((video: HTMLVideoElement) => video.textTracks.length)).toBe(1)
})

test('an expired media URL is refreshed once and playback continues', async ({ page }) => {
  await signIn(page)
  let detailRequests = 0
  await mockApi(page, [
    ['/api/videos/v1', (route) => {
      detailRequests += 1
      return json(route, videoDetail(detailRequests === 1 ? { videoUrl: '/media/expired.mp4' } : {}))
    }],
  ])
  await page.route('**/media/expired.mp4', (route) => route.fulfill({ status: 403, body: 'expired' }))
  await page.goto('/app/videos/v1')
  const player = page.getByTestId('video-player')
  await expect(player).toHaveAttribute('src', SAMPLE_MP4)
  await expect.poll(() => player.evaluate((video: HTMLVideoElement) => video.readyState)).toBeGreaterThan(0)
  await expect(page.getByRole('button', { name: 'Retry video' })).toHaveCount(0)
  expect(detailRequests).toBe(2)
})

test('a video that keeps failing shows a retry instead of an endless spinner', async ({ page }) => {
  await signIn(page)
  await mockApi(page, [
    ['/api/videos/v1', (route) => json(route, videoDetail({ videoUrl: '/media/broken.mp4' }))],
  ])
  await page.route('**/media/broken.mp4', (route) => route.fulfill({ status: 404, body: 'missing' }))
  await page.goto('/app/videos/v1')
  await expect(page.getByRole('button', { name: 'Retry video' })).toBeVisible()
})
