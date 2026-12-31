import { test, expect, type Page } from '@playwright/test'
import { readFile } from 'node:fs/promises'

async function login(page: Page, login: string, password?: string) {
  if (!password) throw Error('Запустите из папки backend команду python -m tests.browser')
  await page.goto('/')
  await page.getByLabel('Логин').fill(login)
  await page.getByLabel('Пароль').fill(password)
  await page.getByRole('button', { name: 'Войти' }).click()
  await expect(
    page.getByRole('heading', { name: login === 'orlov' ? 'Администрирование' : 'Группа риска' }),
  ).toBeVisible()
}

async function order(page: Page, type = 'RISK_SUMMARY') {
  await page.getByRole('button', { name: 'Сформировать отчёт' }).click()
  const accepted = page.waitForResponse((r) => r.url().endsWith('/reports') && r.status() === 202)
  await page.getByRole('button', { name: 'Сформировать', exact: true }).click()
  expect((await accepted).request().postDataJSON().report_type).toBe(type)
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
  await expect(page.getByRole('button', { name: 'Сформировать отчёт' })).toHaveCount(0)
  await page.getByRole('link', { name: 'Случаи риска', exact: true }).click()
  await page.getByRole('combobox', { name: 'Статус случая' }).click()
  await page.locator('.ant-select-item-option-content').filter({ hasText: 'В работе' }).click()
  await expect(page.locator('tbody .status')).toHaveText('В работе')
  await expect(page.getByRole('link', { name: 'Управление', exact: true })).toHaveCount(0)
  await page.getByRole('link', { name: 'Дашборд' }).first().click()
  await expect(page.locator('canvas')).toHaveCount(3)
  await page.waitForFunction(() => document.querySelectorAll('[data-rendered=true]').length === 3)
  await page.screenshot({ path: info.outputPath('charts.png'), fullPage: true, animations: 'disabled' })
  await order(page, 'GROUP_PERFORMANCE')
  await download(page)
})

test('FR-21, US-03 · сводка деканата и переход к уведомлениям во время генерации', async ({ page }) => {
  await login(page, 'volkov', process.env.UI_DEAN)
  await order(page)
  await download(page)
  await page.getByRole('link', { name: /^Уведомления/ }).click()
  await page.getByRole('button', { name: 'Прочитано' }).first().click()
  await expect(page.getByRole('button', { name: 'Прочитано' })).toHaveCount(0)
})

test('FR-16, FR-24 · решение деканата и чтение архива', async ({ page }, info) => {
  await login(page, 'volkov', process.env.UI_DEAN)
  await page.getByRole('link', { name: 'Случаи риска' }).click()
  await expect(page.locator('tbody .status')).toHaveText('Передан в деканат')
  await page.getByRole('link', { name: 'Открыть', exact: true }).click()
  await page.getByRole('combobox', { name: 'Новый статус' }).click()
  await page.locator('.ant-select-item-option-content').filter({ hasText: 'Решён' }).click()
  await page.getByLabel('Решение деканата').fill('Назначена пересдача')
  await page.getByRole('button', { name: 'Сохранить изменения' }).click()
  await expect(page.locator('.status')).toHaveText('Решён')
  await page.getByRole('navigation').getByRole('link', { name: 'Случаи риска' }).click()
  await page.getByRole('combobox', { name: 'Статус случая' }).click()
  await page.locator('.ant-select-item-option-content').filter({ hasText: 'Решён' }).click()
  await expect(page.locator('tbody .status')).toHaveText('Решён')
  await page.screenshot({ path: info.outputPath('cases.png'), animations: 'disabled' })
  await page.getByRole('link', { name: 'Открыть', exact: true }).click()
  await page.reload()
  await expect(page.getByText(/Назначена пересдача/)).toBeVisible()
  await expect(page.getByRole('button', { name: 'Сохранить изменения' })).toHaveCount(0)
})

test('FR-07 · ошибка пересчёта до загрузки плана контроля', async ({ page }) => {
  await login(page, 'orlov', process.env.UI_ADMIN)
  await page.getByRole('button', { name: 'Запустить пересчёт' }).click()
  const accepted = page.waitForResponse(
    (r) => r.url().endsWith('/predictions/recalculate') && r.status() === 202,
  )
  await page.getByRole('dialog').getByRole('button', { name: 'Запустить' }).click()
  const task = (await (await accepted).json()).task_id
  await page.getByRole('link', { name: /^Уведомления/ }).click()
  const failed = page.locator('.notice').filter({ hasText: task })
  await expect(failed).toContainText('Ошибка расчёта прогнозов', { timeout: 20000 })
  await expect(failed).toContainText('Сохранено прогнозов — 0')
  await failed.getByRole('button', { name: 'Прочитано' }).click()
  await expect(failed.getByRole('button')).toHaveCount(0)
  await failed.getByRole('link', { name: 'Перейти к управлению' }).click()
  await expect(page.getByRole('heading', { name: 'Администрирование' })).toBeVisible()
})

test('FR-02, FR-04, FR-07, FR-24 · управление синхронизацией и пересчётом', async ({ page }, info) => {
  const academic: string[] = []
  page.on('request', (req) => {
    if (/api\/v1\/(students|reports|risk-|groups\/)/.test(req.url())) academic.push(req.url())
  })
  await login(page, 'orlov', process.env.UI_ADMIN)
  await expect(page.getByPlaceholder(/Поиск студента/)).toHaveCount(0)
  await expect(page.getByRole('link', { name: 'Группа риска' })).toHaveCount(0)
  await expect(page.getByRole('navigation').getByRole('link')).toHaveText([
    'Управление',
    'Журнал синхронизаций',
    'Уведомления',
  ])
  await page.goto('/risk-groups')
  await expect(page.getByRole('heading', { name: 'Администрирование' })).toBeVisible()
  await page.getByRole('button', { name: 'Запустить синхронизацию' }).click()
  const sync = page.waitForResponse((r) => r.url().endsWith('/sync-jobs') && r.status() === 202)
  await page.getByRole('dialog').getByRole('button', { name: 'Запустить' }).click()
  const id = (await (await sync).json()).sync_job_id
  await page.getByRole('link', { name: 'Журнал синхронизаций', exact: true }).click()
  await expect(page.locator('tr[data-row-key="' + id + '"]')).toContainText('Завершена')
  await page.getByRole('link', { name: 'Управление', exact: true }).click()
  await expect(page.locator('tbody .status').first()).toHaveText('Завершена')
  await page.screenshot({ path: info.outputPath('admin.png'), animations: 'disabled', fullPage: true })
  await page.getByRole('combobox', { name: 'Группа' }).click()
  await page.locator('.ant-select-item-option-content').filter({ hasText: 'ИКБО-01-25' }).click()
  await page.getByRole('combobox', { name: 'Дисциплина' }).click()
  await page.locator('.ant-select-item-option-content').filter({ hasText: 'Математический анализ' }).click()
  await page.getByRole('button', { name: 'Запустить пересчёт' }).click()
  const recalc = page.waitForResponse(
    (r) => r.url().endsWith('/predictions/recalculate') && r.status() === 202,
  )
  await page.getByRole('dialog').getByRole('button', { name: 'Запустить' }).click()
  const response = await recalc
  expect(response.request().postDataJSON()).toEqual({
    group_id: expect.any(Number),
    subject_id: expect.any(Number),
  })
  const task = (await response.json()).task_id
  await expect(page.getByText(task)).toBeVisible()
  await page.getByRole('link', { name: /^Уведомления/ }).click()
  const notice = page.locator('.notice').filter({ hasText: task })
  await expect(notice).toContainText('Пересчёт прогнозов завершён', { timeout: 20000 })
  await expect(notice).toContainText('Сохранено прогнозов — 7')
  await expect(notice).toContainText('ИКБО-01-25')
  await notice.getByRole('link', { name: 'Перейти к управлению' }).click()
  await expect(page.getByRole('heading', { name: 'Администрирование' })).toBeVisible()
  await page.getByRole('link', { name: /^Уведомления/ }).click()
  await page.screenshot({ path: info.outputPath('admin-notices.png'), fullPage: true })
  await page.getByRole('link', { name: 'Открыть журнал синхронизаций' }).click()
  await expect(page.getByRole('heading', { name: 'Журнал синхронизаций' })).toBeVisible()
  await expect(page.getByText(/Синхронизация прервана/)).toBeVisible()
  expect(academic).toEqual([])
})
