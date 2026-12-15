import { expect, test, type Page } from '@playwright/test'
import { horizontalOverflow, json, mockApi, signIn } from './support'

// Layout and workflow checks for the UI review fixes (hero, sample, example
// cards, footer wordmark, anchor jumps, bento, progress links, delete).

const JOB = 'a1b2c3d4e5f6'

function rawJob(overrides: Record<string, unknown> = {}) {
  return {
    job_id: JOB, prompt: 'How does GPS work?', audience: 'beginner', style: 'clean-diagrams',
    target_duration_seconds: 120, status: 'running', progress: 42, elapsed_sec: 30, stage: 'rendering',
    detail: 'Rendering scene 2',
    scenes: [
      { index: 0, title: 'Satellites broadcast time', narration: 'Each satellite sends its clock.', status: 'done' },
      { index: 1, title: 'Distances from delays', narration: 'Delay times speed gives distance.', status: 'active' },
    ],
    script: {
      answer: { title: 'How GPS finds you', direct_answer: 'Your phone times signals from four satellites.' },
      storyboard: { scenes: [{ index: 0, title: 'Satellites broadcast time', narration: 'Each satellite sends its clock.' }] },
      awaiting_review: false,
    },
    ...overrides,
  }
}

function library(listedProgress = 10) {
  return {
    videos: [
      { id: JOB, title: 'How does GPS work?', durationSec: 120, audience: 'beginner', createdAt: new Date().toISOString(), status: 'generating', progressPercent: listedProgress },
      { id: 'v2aaaaaaaaaa', title: 'How GPS Works', durationSec: 119, audience: 'beginner', createdAt: new Date().toISOString(), status: 'ready' },
      { id: 'v3aaaaaaaaaa', title: 'Why the sky is blue', durationSec: 60, audience: 'beginner', createdAt: new Date().toISOString(), status: 'ready' },
    ],
    total: 2,
    next_offset: null,
  }
}

async function box(page: Page, selector: string) {
  const bounds = await page.locator(selector).first().boundingBox()
  if (!bounds) throw new Error('No box for ' + selector)
  return bounds
}

test.describe('landing layout', () => {
  test.use({ reducedMotion: 'reduce' })

  test('"Try this" stays inside every example card', async ({ page, isMobile }) => {
    await mockApi(page, [])
    await page.goto('/')
    const cards = page.locator('#examples a[aria-label^="Try this question"]')
    await expect(cards).toHaveCount(3)
    for (let index = 0; index < 3; index += 1) {
      const card = cards.nth(index)
      await card.scrollIntoViewIfNeeded()
      if (!isMobile) await card.hover()
      const outer = await card.boundingBox()
      const button = await card.getByText('Try this', { exact: true }).boundingBox()
      expect(outer && button).toBeTruthy()
      expect(button!.y + button!.height).toBeLessThanOrEqual(outer!.y + outer!.height - 4)
      expect(button!.x).toBeGreaterThanOrEqual(outer!.x)
      expect(button!.x + button!.width).toBeLessThanOrEqual(outer!.x + outer!.width)
    }
  })

  test('the sample input column runs exactly the height of the video', async ({ page, isMobile }) => {
    test.skip(isMobile, 'stacked on phones')
    await mockApi(page, [])
    await page.goto('/')
    await page.locator('#sample').scrollIntoViewIfNeeded()
    const video = await box(page, '#sample video')
    const ask = await box(page, '#sample [class*="sampleAsk"]')
    const cta = await box(page, '#sample [class*="sampleCta"]')
    expect(Math.abs(ask.y - video.y)).toBeLessThanOrEqual(1)
    expect(Math.abs(cta.y + cta.height - (video.y + video.height))).toBeLessThanOrEqual(1)
  })

  test('the footer wordmark is stretched and its bottom quarter is cut off by the page end', async ({ page }) => {
    await mockApi(page, [])
    await page.goto('/')
    await page.evaluate(() => document.fonts.ready)
    await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight))
    const result = await page.evaluate(() => {
      const mark = document.querySelector('[class*="footerWordmark"]') as HTMLElement
      const word = mark.querySelector('span') as HTMLElement
      const fontSize = parseFloat(getComputedStyle(mark).fontSize)
      const stretch = parseFloat(getComputedStyle(mark).getPropertyValue('--stretch'))
      const boxBottom = mark.getBoundingClientRect().bottom + window.scrollY
      return {
        stretch,
        scaled: word.getBoundingClientRect().height / word.offsetHeight,
        // Caps run from .137em to .864em in Inter at line-height 1.
        visibleCap: (mark.getBoundingClientRect().height / stretch - .137 * fontSize) / (.727 * fontSize),
        gapBelow: document.documentElement.scrollHeight - boxBottom,
        bodyPadding: parseFloat(getComputedStyle(document.body).paddingBottom),
      }
    })
    expect(result.stretch).toBeGreaterThan(1.2)
    expect(result.scaled).toBeCloseTo(result.stretch, 2)
    expect(result.visibleCap).toBeCloseTo(.75, 2)
    // Phones keep the page's bottom padding for the fixed "Start explaining" dock.
    expect(Math.abs(result.gapBelow - result.bodyPadding)).toBeLessThanOrEqual(1)
  })

  test('the hero keeps a wide demo and a three-line headline without overflow', async ({ page, isMobile }) => {
    await mockApi(page, [])
    await page.goto('/')
    await page.evaluate(() => document.fonts.ready)
    const metrics = await page.evaluate(() => {
      const h1 = document.querySelector('h1') as HTMLElement
      const fontSize = parseFloat(getComputedStyle(h1).fontSize)
      return { lines: Math.round(h1.getBoundingClientRect().height / (fontSize * .94)), demo: document.getElementById('hero-demo')!.getBoundingClientRect().width }
    })
    expect(metrics.lines).toBe(3)
    if (!isMobile) expect(metrics.demo).toBeGreaterThan(560)
    expect(await horizontalOverflow(page)).toBe(0)
  })
})

test('the landing nav keeps one height, so a jump lands exactly below it', async ({ page, isMobile }) => {
  await mockApi(page, [])
  await page.goto('/')
  const heights = new Set<number>()
  const navHeight = () => page.evaluate(() => Math.round(document.querySelector('header')!.getBoundingClientRect().height))
  heights.add(await navHeight())
  if (isMobile) {
    await page.getByRole('button', { name: 'Open navigation' }).click()
    await page.locator('#mobile-navigation').getByRole('link', { name: /Features/ }).click()
  } else {
    await page.getByRole('navigation', { name: 'Marketing navigation' }).getByRole('link', { name: 'Features' }).click()
  }
  await expect.poll(async () => {
    heights.add(await navHeight())
    return page.evaluate(() => Math.round(document.getElementById('features')!.getBoundingClientRect().top))
  }, { timeout: 8000 }).toBe(68)
  expect([...heights]).toEqual([68])
})

test('"Not sure what to ask?" right cards add up to the left card exactly', async ({ page, isMobile }) => {
  test.skip(isMobile, 'one column on phones')
  await signIn(page)
  await mockApi(page, [])
  await page.goto('/app')
  const left = page.getByRole('link', { name: 'Try this question: How do neural networks learn?' })
  await left.scrollIntoViewIfNeeded()
  await page.waitForTimeout(700)
  const big = (await left.boundingBox())!
  const top = (await page.getByRole('link', { name: /compiler understand code/ }).boundingBox())!
  const bottom = (await page.getByRole('link', { name: /Moon fall onto Earth/ }).boundingBox())!
  expect(Math.abs(top.y - big.y)).toBeLessThanOrEqual(1)
  expect(Math.abs(bottom.y + bottom.height - (big.y + big.height))).toBeLessThanOrEqual(1)
  expect(Math.abs(top.height - bottom.height)).toBeLessThanOrEqual(1)
})

test('the progress page shows the video progress first and the written answer below it', async ({ page }) => {
  await signIn(page)
  await mockApi(page, [['/api/jobs/' + JOB, (route) => json(route, rawJob())]])
  await page.goto('/app/create?job=' + JOB)
  const panel = page.getByTestId('script-panel')
  await expect(panel).toBeVisible()
  const progressBottom = await page.getByRole('button', { name: 'Cancel' }).evaluate((el) => el.getBoundingClientRect().bottom)
  const panelTop = await panel.evaluate((el) => el.getBoundingClientRect().top)
  expect(panelTop).toBeGreaterThan(progressBottom)
})

test('a generating card shows live progress on its title edge and opens the progress page', async ({ page }) => {
  await signIn(page)
  await mockApi(page, [
    ['/api/videos', (route) => json(route, library(10))],
    ['/api/jobs/' + JOB, (route) => json(route, rawJob({ progress: 42 }))],
  ])
  await page.goto('/app/videos')
  const bar = page.getByRole('progressbar', { name: '42% complete' })
  await expect(bar).toBeVisible()
  const card = page.getByRole('link', { name: /How does GPS work\? \(generating, 42%\)/ })
  const title = await card.getByRole('heading').boundingBox()
  const line = (await bar.boundingBox())!
  expect(line.y + line.height).toBeLessThanOrEqual(title!.y)
  expect(title!.y - (line.y + line.height)).toBeLessThan(20)
  await bar.click()
  await expect(page).toHaveURL(new RegExp('/app/create\\?job=' + JOB))
})

test('the header progress chip opens the running video’s progress page', async ({ page, isMobile }) => {
  test.skip(isMobile, 'the chip is hidden on phones')
  await signIn(page)
  await page.addInitScript((id) => sessionStorage.setItem('simi_active_job_id', id), JOB)
  await mockApi(page, [
    ['/api/videos', (route) => json(route, library())],
    ['/api/jobs/' + JOB, (route) => json(route, rawJob({ progress: 83 }))],
  ])
  await page.goto('/app/videos')
  const chip = page.getByRole('link', { name: 'Video in progress, 83%: open its progress page' })
  await expect(chip).toBeVisible()
  await chip.click()
  await expect(page).toHaveURL(new RegExp('/app/create\\?job=' + JOB))
})

test.describe('delete', () => {
// Smooth scrolling would keep moving the card while Playwright scrolls it into view.
test.use({ reducedMotion: 'reduce' })

test('delete asks first, then hides the video through the owner-only endpoint', async ({ page }) => {
  await signIn(page)
  const deletes: string[] = []
  await mockApi(page, [
    ['/api/videos', (route) => json(route, library())],
    ['/api/jobs/' + JOB, (route) => json(route, rawJob())],
    ['/api/videos/v2aaaaaaaaaa', (route) => {
      deletes.push(route.request().method())
      return json(route, { id: 'v2aaaaaaaaaa', deleted: true })
    }],
  ])
  await page.goto('/app/videos')
  await expect(page.getByRole('heading', { name: 'My videos · 2' })).toBeVisible()

  await page.getByRole('button', { name: 'More options for How GPS Works' }).click()
  await page.getByRole('menuitem', { name: 'Delete' }).click()
  const dialog = page.getByRole('dialog', { name: 'Delete this video?' })
  await expect(dialog).toBeVisible()
  await expect(dialog.getByRole('button', { name: 'Cancel' })).toBeFocused()
  await dialog.getByRole('button', { name: 'Cancel' }).click()
  await expect(dialog).toBeHidden()
  expect(deletes).toEqual([])

  await page.getByRole('button', { name: 'More options for How GPS Works' }).click()
  await page.getByRole('menuitem', { name: 'Delete' }).click()
  await dialog.getByRole('button', { name: 'Delete video' }).click()
  await expect(dialog).toBeHidden()
  expect(deletes).toEqual(['DELETE'])
  await expect(page.getByRole('link', { name: 'How GPS Works', exact: true })).toHaveCount(0)
  await expect(page.getByRole('heading', { name: 'My videos · 1' })).toBeVisible()
  await expect(page.getByRole('status').filter({ hasText: 'Video deleted' })).toBeVisible()
})

test('a failed delete keeps the video and says why', async ({ page }) => {
  await signIn(page)
  await mockApi(page, [
    ['/api/videos', (route) => json(route, library())],
    ['/api/jobs/' + JOB, (route) => json(route, rawJob())],
    ['/api/videos/v2aaaaaaaaaa', (route) => json(route, { error: 'Deleting videos is not available yet. Try again later.', code: 'delete_unavailable' }, 503)],
  ])
  await page.goto('/app/videos')
  await page.getByRole('button', { name: 'More options for How GPS Works' }).click()
  await page.getByRole('menuitem', { name: 'Delete' }).click()
  const dialog = page.getByRole('dialog', { name: 'Delete this video?' })
  await dialog.getByRole('button', { name: 'Delete video' }).click()
  await expect(dialog.getByRole('alert')).toContainText('not available yet')
  await dialog.getByRole('button', { name: 'Cancel' }).click()
  await expect(page.getByRole('link', { name: 'How GPS Works', exact: true })).toHaveCount(1)
})
})
