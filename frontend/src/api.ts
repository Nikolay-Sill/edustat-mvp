import { useQuery } from '@tanstack/react-query'

export type Group = { group_id: number; group_name: string }
export type Subject = { subject_id: number; subject_name: string }
export type Student = Group & { student_id: number; full_name: string; email: string }
export type Factor = { factor: string; value: number; unit?: string }
export type Level = 'LOW' | 'MEDIUM' | 'HIGH'
export type Prediction = {
  prediction_id: number
  subject_id: number
  risk_level: Level
  risk_probability: number
  top_factors: Factor[]
  created_at: string
}
export type Risk = Subject &
  Pick<Student, 'student_id' | 'full_name' | 'group_name'> &
  Pick<Prediction, 'risk_level' | 'risk_probability' | 'top_factors'> & {
    risk_case_id?: number
    calculated_at: string
  }
export type Page<T> = { items: T[]; total_elements: number; total_pages: number }
export type Notice = {
  notification_id: number
  title: string
  body?: string
  link?: string
  type: string
  is_read: boolean
  created_at: string
}
export type Profile = {
  staff_id: number
  full_name: string
  role: 'TEACHER' | 'DEAN_OFFICE' | 'ADMIN'
  permissions: string[]
  case_statuses: string[]
}
export function useProfile() {
  return useData<Profile>('/auth/me', {}, true, 60000)
}
export type Case = {
  full_name: string
  group_name: string
  subject_name: string
  risk_case_id: number
  student_id: number
  subject_id: number
  prediction_id: number
  status: string
  allowed_transitions: string[]
  measure?: string
  comment?: string
  dean_decision?: string
  created_at: string
  closed_at?: string
}
export type Metrics = {
  students_total: number
  avg_score_pct?: number
  risk_distribution: Record<Level, number>
  calculated_at?: string
  weekly_metrics: { week_start: string; avg_score_pct?: number; avg_actions_per_student: number }[]
}
export type Report = {
  report_id: string
  status: 'QUEUED' | 'IN_PROGRESS' | 'READY' | 'FAILED'
  report_type: string
  ready_at?: string
}
export type Filters = { group_id?: number; subject_id?: number }
type Params = Record<string, string | number | boolean | undefined>

export async function request(path: string, method = 'GET', body?: unknown) {
  const token = sessionStorage.getItem('access')
  const response = await fetch('/api/v1' + path, {
    method,
    headers: {
      ...(token ? { Authorization: 'Bearer ' + token } : {}),
      ...(body ? { 'Content-Type': 'application/json' } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  })
  if (!response.ok) {
    if (response.status === 401 && token && token === sessionStorage.getItem('access'))
      window.dispatchEvent(new Event('expired'))
    const problem = await response.json().catch(() => ({}))
    throw new Error(
      (problem.detail || 'Ошибка запроса ' + response.status) +
        (problem.trace_id ? ' · Код ' + problem.trace_id : ''),
    )
  }
  return response
}

export async function api<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const response = await request(path, method, body)
  return response.status === 204 ? (undefined as T) : response.json()
}

export function useData<T>(path: string, params: Params = {}, enabled = true, interval?: number) {
  const query = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) if (value !== undefined) query.set(key, String(value))
  return useQuery({
    queryKey: [path, params],
    queryFn: () => api<T>(path + '?' + query),
    enabled,
    refetchInterval: interval,
  })
}

export function useGroups() {
  return useQuery({
    queryKey: ['/groups'],
    queryFn: async () => {
      const first = await api<Page<Group>>('/groups?size=100')
      const groups = [...first.items]
      for (let page = 2; page <= first.total_pages; page++)
        groups.push(...(await api<Page<Group>>('/groups?size=100&page=' + page)).items)
      return groups
    },
    staleTime: 60000,
  })
}
export function useSubjects(group_id?: number) {
  return useData<{ items: Subject[] }>('/subjects', { group_id })
}
export function useNotices(unread_only: boolean) {
  return useData<{ items: Notice[] }>('/notifications', { unread_only }, true, 10000)
}
export const dateText = (iso?: string) =>
  iso ? new Date(iso).toLocaleString('ru-RU', { dateStyle: 'short', timeStyle: 'short' }) : '—'
export const numberText = (n: number) => n.toLocaleString('ru-RU', { maximumFractionDigits: 2 })
