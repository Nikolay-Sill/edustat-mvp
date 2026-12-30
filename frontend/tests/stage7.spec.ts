import { test, expect, type Page } from '@playwright/test'
import { readFile } from 'node:fs/promises'

async function login(page: Page, login: string, password?: string) {
  if (!password) throw Error('Запустите из папки backend команду python -m tests.browser')
  await page.goto('/')
  await page.getByLabel('Логин').fill(login)
  await page.getByLabel('Пароль').fill(password)
  await page.getByRole('button', { name: 'Войти' }).click()
  await expect(page.getByRole('heading', { name: 'Группа риска' })).toBeVisible()
}

async function order(page: Page) {
  await page.getByRole('button', { name: 'Сформировать отчёт' }).click()
  const accepted = page.waitForResponse((r) => r.url().endsWith('/reports') && r.status() === 202)
  await page.getByRole('button', { name: 'Сформировать', exact: true }).click()
  await accepted
  await expect(page.getByText(/Отчёт поставлен/)).toBeVisible()
  await page.getByRole('button', { name: 'Продолжить работу' }).click()
  await expect(page.getByRole('dialog')).not.toBeVisible()
}

async function download(page: Page) {
  await page.getByRole('link', { name: /^Уведомления/ }).click()
  await page.getByRole('link', { name: 'Открыть отчёт' }).first().click({ timeout: 30000 })
  const result = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Скачать XLSX' }).click()
  const file = await result
  expect(file.suggestedFilename()).toMatch(/\.xlsx$/)
  expect((await readFile(await file.path())).subarray(0, 2).toString()).toBe('PK')
}

test('FR-14, FR-18, FR-21, FR-22 · сценарий преподавателя', async ({ page }, info) => {
  await login(page, 'smirnov', process.env.UI_TEACHER)
  await expect(page.getByText('Высокий', { exact: true }).first()).toBeVisible()
  await page.screenshot({ path: info.outputPath('risk.png'), animations: 'disabled', fullPage: true })
  await page.getByRole('combobox', { name: 'Уровень риска' }).click()
  await page.locator('.ant-select-item-option-content').filter({ hasText: 'Высокий' }).click()
  await expect(page.locator('tbody .level')).toHaveCount(2)
  await page.getByRole('button', { name: 'Сбросить фильтры' }).click()
  await expect(page.locator('tbody .level')).toHaveCount(7)
  await page.getByPlaceholder('Поиск студента по ФИО или e-mail').fill('student017')
  await page.locator('.options button').first().click()
  await expect(page.getByText('Пропущено заданий')).toBeVisible()
  await page.keyboard.press('Escape')
  await page.locator('table').getByText('Открыть', { exact: true }).first().click()
  await expect(page.getByText('Вероятность задолженности')).toBeVisible()
  await page.screenshot({ path: info.outputPath('case.png'), animations: 'disabled', fullPage: true })
  await page.getByRole('combobox', { name: 'Новый статус' }).click()
  await page.getByText('В работе', { exact: true }).last().click()
  await page.getByLabel('Мера поддержки').fill('Консультация')
  await page.getByRole('button', { name: 'Сохранить изменения' }).click()
  await expect(page.locator('.status')).toHaveText('В работе')
  await order(page)
  await download(page)
  await page.getByRole('link', { name: 'Дашборд' }).first().click()
  await expect(page.locator('canvas')).toHaveCount(3)
  await page.waitForFunction(() => document.querySelectorAll('[data-rendered=true]').length === 3)
  await page.screenshot({ path: info.outputPath('charts.png'), fullPage: true, animations: 'disabled' })
})

test('FR-21, US-03 · сводка деканата и переход к уведомлениям во время генерации', async ({ page }) => {
  await login(page, 'volkov', process.env.UI_DEAN)
  await order(page)
  await download(page)
  await page.getByRole('link', { name: /^Уведомления/ }).click()
  await page.getByRole('button', { name: 'Прочитано' }).first().click()
  await expect(page.getByRole('button', { name: 'Прочитано' })).toHaveCount(0)
})
