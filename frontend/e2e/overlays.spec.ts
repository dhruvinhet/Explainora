import { expect, test } from '@playwright/test'
import { horizontalOverflow, json, mockApi, signIn } from './support'

test.describe('mobile overlays at 320 x 568', () => {
  test.use({ viewport: { width: 320, height: 568 } })

  test('Eko leaves the navigation reachable, keeps focus inside and closes with Escape', async ({ page }) => {
    await mockApi(page, [])
    await page.goto('/')
    await page.getByRole('button', { name: 'Open help chat' }).click()
    const panel = page.getByRole('dialog', { name: /Eko is here to help/ })
    await expect(panel).toBeVisible()

    const menu = page.getByRole('button', { name: 'Open navigation' })
    const [panelBox, menuBox] = await Promise.all([panel.boundingBox(), menu.boundingBox()])
    expect(panelBox && menuBox && panelBox.y >= menuBox.y + menuBox.height).toBeTruthy()

    for (let step = 0; step < 12; step += 1) {
      await page.keyboard.press('Tab')
      expect(await panel.evaluate((element) => element.contains(document.activeElement))).toBe(true)
    }
    await page.keyboard.press('Shift+Tab')
    expect(await panel.evaluate((element) => element.contains(document.activeElement))).toBe(true)

    await page.keyboard.press('Escape')
    await expect(panel).toBeHidden()
    await expect(page.getByRole('button', { name: 'Open help chat' })).toBeFocused()
  })

  test('Eko closes from its own close button, an outside tap and navigation', async ({ page }) => {
    await mockApi(page, [])
    await page.goto('/')
    const launcher = page.getByRole('button', { name: 'Open help chat' })
    const panel = page.getByRole('dialog', { name: /Eko is here to help/ })

    await launcher.click()
    await panel.getByRole('button', { name: 'Close help chat' }).click()
    await expect(panel).toBeHidden()

    await launcher.click()
    await page.mouse.click(10, 300)
    await expect(panel).toBeHidden()

    await launcher.click()
    await page.evaluate(() => { window.history.pushState({}, '', '/support'); window.dispatchEvent(new PopStateEvent('popstate')) })
    await expect(panel).toBeHidden()
  })

  test('Studio and My Videos fit the viewport', async ({ page }) => {
    await signIn(page)
    await mockApi(page, [
      ['/api/videos', (route) => json(route, {
        videos: [{ id: 'a', title: 'How do tides work?', durationSec: 120, audience: 'beginner', createdAt: '2026-12-01T00:00:00Z', posterUrl: null, status: 'ready' }],
        total: 1,
        next_offset: null,
      })],
    ])
    await page.goto('/app')
    await expect(page.locator('textarea')).toBeVisible()
    expect(await horizontalOverflow(page)).toBeLessThanOrEqual(0)
    for (const tabs of await page.getByRole('tablist').all()) {
      expect(await tabs.evaluate((element) => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(0)
    }

    await page.goto('/app/videos')
    await expect(page.getByRole('link', { name: 'How do tides work?' })).toBeVisible()
    expect(await horizontalOverflow(page)).toBeLessThanOrEqual(0)
    const filters = page.getByRole('group', { name: 'Filter videos by audience' })
    expect(await filters.evaluate((element) => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(0)
  })
})

test('the conversation is discarded on sign-out', async ({ page }) => {
  await signIn(page)
  await mockApi(page, [
    ['/api/chat', (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ topic: null, reply: 'Happy to help.', actions: [] }) })],
  ])
  await page.goto('/app')
  await page.getByRole('button', { name: 'Open help chat' }).click()
  const panel = page.getByRole('dialog', { name: /Eko is here to help/ })
  await panel.getByRole('textbox', { name: 'Your question' }).fill('A private question')
  await panel.getByRole('button', { name: 'Send' }).click()
  await expect(panel.getByText('Happy to help.')).toBeVisible()

  await page.keyboard.press('Escape')
  await page.getByRole('button', { name: 'Open account menu for E2E Tester' }).click()
  await page.getByRole('menuitem', { name: /Log out/ }).click()
  await expect(page).toHaveURL(/\/$/)
  await page.getByRole('button', { name: 'Open help chat' }).click()
  await expect(page.getByRole('dialog', { name: /Eko is here to help/ })).toBeVisible()
  await expect(page.getByRole('dialog', { name: /Eko is here to help/ }).getByText('A private question')).toHaveCount(0)
})
