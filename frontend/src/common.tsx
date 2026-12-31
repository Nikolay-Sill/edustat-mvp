import { Alert, Empty, Select, Spin } from 'antd'
import { type Factor, type Filters, type Level, numberText, useGroups, useSubjects } from './api'

export const levels = { HIGH: 'Высокий', MEDIUM: 'Средний', LOW: 'Низкий' }
export const statuses: Record<string, string> = {
  NEW: 'Новый',
  IN_PROGRESS: 'В работе',
  ESCALATED: 'Передан в деканат',
  RESOLVED: 'Решён',
  FALSE_POSITIVE: 'Ложное срабатывание',
}
const names: Record<string, string> = {
  avg_score_pct: 'Средний балл',
  avg_test_score_pct: 'Средний балл за тесты',
  submitted_share: 'Доля сданных заданий',
  missed_assignments: 'Пропущено заданий',
  actions_7d: 'Действий за 7 дней',
  actions_14d: 'Действий за 14 дней',
  active_days_14d: 'Активных дней за 14 дней',
  activity_drop_14d: 'Изменение активности за 14 дней',
  actions_total: 'Всего действий',
  days_since_last_activity: 'Дней без активности',
  test_actions_total: 'Действий в тестах',
  forum_actions_total: 'Действий на форумах',
}
export function Feedback({ error, loading }: { error?: Error | null; loading?: boolean }) {
  if (error) return <Alert type="error" showIcon title={error.message} />
  if (loading)
    return (
      <div className="loading">
        <Spin />
      </div>
    )
  return null
}
export function Blank({ text }: { text: string }) {
  return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={text} />
}
export function BadgeLevel({ value }: { value: Level }) {
  return <span className={'level ' + value}>{levels[value]}</span>
}
export function Factors({ items }: { items: Factor[] }) {
  return items.length ? (
    <div className="factors">
      {items.map((f) => (
        <div key={f.factor}>
          <span>{names[f.factor] || f.factor}</span>
          <b>
            {numberText(f.value * (f.unit === 'ratio' ? 100 : 1))}
            {['ratio', 'percent'].includes(f.unit || '') ? ' %' : ''}
          </b>
        </div>
      ))}
    </div>
  ) : (
    <span>Нет данных о факторах</span>
  )
}
export function GroupFilters({
  value,
  onChange,
  required = false,
}: {
  value: Filters
  onChange: (f: Filters) => void
  required?: boolean
}) {
  const groups = useGroups(),
    subjects = useSubjects(value.group_id)
  return (
    <>
      <Select
        aria-label="Группа"
        placeholder="Все группы"
        showSearch={{ optionFilterProp: 'label' }}
        allowClear={!required}
        loading={groups.isLoading}
        value={value.group_id}
        onChange={(group_id) => onChange({ group_id })}
        options={groups.data?.map((g) => ({ label: g.group_name, value: g.group_id }))}
      />
      <Select
        aria-label="Дисциплина"
        placeholder="Все дисциплины"
        showSearch={{ optionFilterProp: 'label' }}
        allowClear
        loading={subjects.isLoading}
        value={value.subject_id}
        onChange={(subject_id) => onChange({ ...value, subject_id })}
        options={subjects.data?.items.map((s) => ({ label: s.subject_name, value: s.subject_id }))}
      />
      <Feedback error={groups.error || subjects.error} />
    </>
  )
}
