import { measure, report } from './config.js'
export { options, setup } from './config.js'

export default function (token) {
  measure('/risk-groups', token, body => body.items.length > 0)
}

export function handleSummary(data) { return report('risk-groups', data) }
