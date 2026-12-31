import http from 'k6/http'
import { Counter, Trend } from 'k6/metrics'
import exec from 'k6/execution'

const base = __ENV.BASE_URL || 'http://127.0.0.1:8000/api/v1'
const duration = new Trend('api_ms', true)
const errors = new Counter('api_errors')
const requests = new Counter('api_requests')
const phase = { executor: 'constant-arrival-rate', rate: 100, timeUnit: '1s',
  preAllocatedVUs: 160, maxVUs: 200, gracefulStop: '15s' }

const scenarios = {
  warmup: { ...phase, duration: '30s' },
  measurement: { ...phase, startTime: '45s', duration: '120s' },
}
// В handleSummary k6 может вернуть пустой объект options.scenarios.
const profile = JSON.stringify(scenarios)
export const options = {
  scenarios,
  summaryTrendStats: ['med', 'p(95)', 'p(99)', 'max'],
  thresholds: {
    api_ms: ['p(95)<=1500'],
    api_errors: ['count==0'],
    api_requests: ['count==12000'],
    'dropped_iterations{scenario:measurement}': ['count==0'],
  },
}

export function setup() {
  if (!__ENV.LOGIN || !__ENV.PASSWORD) throw Error('Укажите LOGIN и PASSWORD')
  const res = http.post(base + '/auth/login',
    JSON.stringify({ login: __ENV.LOGIN, password: __ENV.PASSWORD }),
    { headers: { 'Content-Type': 'application/json' } })
  if (res.status !== 200 || !res.json('access_token')) throw Error('Ошибка входа')
  return res.json('access_token')
}

export function measure(path, token, valid) {
  const res = http.get(base + path, { headers: { Authorization: 'Bearer ' + token },
    redirects: 0, timeout: '10s' })
  let ok = false
  try { ok = res.status === 200 && valid(res.json()) } catch (_) { ok = false }
  if (exec.scenario.name === 'warmup') {
    if (!ok && exec.scenario.iterationInTest === 0) exec.test.abort('Проверьте доступ и данные, HTTP ' + res.status)
    return
  }
  duration.add(res.timings.duration)
  requests.add(1)
  errors.add(ok ? 0 : 1)
}

export function report(name, data) {
  const metrics = {}
  for (const key of Object.keys(options.thresholds)) metrics[key] = data.metrics[key]
  const json = JSON.stringify({ name, scenarios: JSON.parse(profile), metrics }, null, 2) + '\n'
  return { stdout: json, ['results/' + name + '.json']: json }
}
