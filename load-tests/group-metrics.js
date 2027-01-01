import { measure, report } from './config.js'
export { options, setup } from './config.js'

const id = Number(__ENV.GROUP_ID)
if (!Number.isSafeInteger(id) || id <= 0) throw Error('Укажите GROUP_ID')

export default function (token) {
  measure('/groups/' + id + '/metrics', token, body =>
    body.group_id === id && body.students_total > 0 &&
    Object.values(body.risk_distribution).some(count => count > 0))
}

export function handleSummary(data) { return report('group-metrics', data) }
