import { useEffect, useRef } from 'react'
import { Navigate, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { init, use, type EChartsCoreOption } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { PieChart, LineChart, BarChart } from 'echarts/charts'
import { TooltipComponent, GridComponent, LegendComponent, AriaComponent } from 'echarts/components'
import { TeamOutlined, FlagOutlined, ReadOutlined } from '@ant-design/icons'
import { dateText, numberText, type Level, type Metrics, useData, useGroups } from './api'
import { Blank, Feedback, GroupFilters, levels } from './common'
import { OrderReport } from './Reports'

use([
  CanvasRenderer,
  PieChart,
  LineChart,
  BarChart,
  TooltipComponent,
  GridComponent,
  LegendComponent,
  AriaComponent,
])

function Chart({ option }: { option: EChartsCoreOption }) {
  const el = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const chart = init(el.current)
    const node = el.current!
    node.dataset.rendered = 'false'
    chart.on('finished', () => {
      node.dataset.rendered = 'true'
    })
    chart.setOption({
      aria: { enabled: true },
      animationDuration: 380,
      textStyle: { fontFamily: 'Segoe UI, sans-serif', color: '#50647b' },
      ...option,
    })
    const resize = new ResizeObserver(() => chart.resize())
    resize.observe(el.current!)
    return () => {
      resize.disconnect()
      chart.dispose()
    }
  }, [option])
  return <div className="chart" ref={el} />
}
const colors = { LOW: '#099982', MEDIUM: '#eba737', HIGH: '#dc5a63' }
const order: Level[] = ['LOW', 'MEDIUM', 'HIGH']
function Charts({ data }: { data: Metrics }) {
  const weeks = data.weekly_metrics
  const dist = data.risk_distribution
  const axes = {
    tooltip: { trigger: 'axis' },
    grid: { top: 16, bottom: 35, right: 22, left: 52 },
    xAxis: {
      type: 'category',
      axisLabel: { hideOverlap: true },
      axisTick: { show: false },
      axisLine: { lineStyle: { color: '#dde5eb' } },
      data: weeks.map((w) => w.week_start.slice(5).split('-').reverse().join('.')),
    },
  }
  const yAxis = { type: 'value', min: 0, splitLine: { lineStyle: { color: '#e9eef2', type: 'dashed' } } }
  return (
    <>
      <div className="cards">
        <section className="panel stat">
          <span className="tile">
            <TeamOutlined />
          </span>
          <div>
            Студентов в группе<strong>{data.students_total}</strong>
          </div>
        </section>
        <section className="panel stat">
          <span className="tile">
            <ReadOutlined />
          </span>
          <div>
            Средний балл
            <strong>{data.avg_score_pct === undefined ? '—' : numberText(data.avg_score_pct) + ' %'}</strong>
          </div>
        </section>
        <section className="panel stat">
          <span className="tile">
            <FlagOutlined />
          </span>
          <div>
            Высокий риск<strong>{dist.HIGH}</strong>
          </div>
        </section>
      </div>
      <div className="charts">
        <section className="panel">
          <h2>Уровни риска</h2>
          <p>Студенты с прогнозом</p>
          {order.some((key) => dist[key]) ? (
            <Chart
              option={{
                tooltip: { trigger: 'item', formatter: '{b} · {d}%' },
                legend: { bottom: 0, icon: 'circle', itemGap: 15 },
                series: [
                  {
                    type: 'pie',
                    radius: ['52%', '78%'],
                    center: ['50%', '43%'],
                    label: { show: false },
                    itemStyle: { borderRadius: 5, borderColor: 'white', borderWidth: 3 },
                    data: order.map((key) => ({
                      name: levels[key] + ' · ' + dist[key],
                      value: dist[key],
                      itemStyle: { color: colors[key] },
                    })),
                  },
                ],
              }}
            />
          ) : (
            <Blank text="Прогнозов пока нет" />
          )}
        </section>
        <section className="panel">
          <h2>Динамика среднего балла</h2>
          <p>В процентах от максимума по неделям</p>
          {weeks.some((w) => w.avg_score_pct !== undefined) ? (
            <Chart
              option={{
                ...axes,
                yAxis: { ...yAxis, max: 100 },
                series: [
                  {
                    type: 'line',
                    name: 'Средний балл, %',
                    symbolSize: 9,
                    itemStyle: { color: '#09796c' },
                    lineStyle: { width: 3 },
                    areaStyle: { color: '#def5ed' },
                    data: weeks.map((w) => w.avg_score_pct ?? null),
                  },
                ],
              }}
            />
          ) : (
            <Blank text="За восемь недель оценок нет" />
          )}
        </section>
      </div>
      <section className="panel">
        <h2>Активность в LMS</h2>
        <p>Среднее число действий на студента за неделю</p>
        <Chart
          option={{
            ...axes,
            yAxis,
            series: [
              {
                type: 'bar',
                barMaxWidth: 56,
                name: 'Действий на студента',
                itemStyle: { color: '#547acb', borderRadius: [6, 6, 0, 0] },
                data: weeks.map((w) => w.avg_actions_per_student),
              },
            ],
          }}
        />
      </section>
      <p>Даты на графиках обозначают начало недели. Последняя неделя может быть неполной.</p>
    </>
  )
}

export default function Dashboard() {
  const group_id = Number(useParams().id),
    [params] = useSearchParams(),
    navigate = useNavigate()
  const subject_id = Number(params.get('subject_id')) || undefined
  const groups = useGroups()
  const metrics = useData<Metrics>('/groups/' + group_id + '/metrics', { subject_id }, !!group_id)
  if (!group_id && groups.data?.length)
    return <Navigate replace to={'/groups/' + groups.data[0].group_id + '/dashboard'} />
  return (
    <>
      <div className="title">
        <div>
          <h1>Дашборд группы</h1>
          <p>
            {metrics.data?.calculated_at
              ? 'Последний прогноз · ' + dateText(metrics.data.calculated_at)
              : 'Успеваемость и активность'}
          </p>
        </div>
        {group_id > 0 && <OrderReport group_id={group_id} subject_id={subject_id} performance />}
      </div>
      <div className="filters standalone">
        <GroupFilters
          value={{ group_id: group_id || undefined, subject_id }}
          required
          onChange={(f) =>
            navigate(
              '/groups/' + f.group_id + '/dashboard' + (f.subject_id ? '?subject_id=' + f.subject_id : ''),
            )
          }
        />
      </div>
      <Feedback error={metrics.error} loading={metrics.isLoading || groups.isLoading} />
      {groups.data?.length === 0 && <Blank text="Нет доступных групп" />}
      {metrics.data && <Charts data={metrics.data} />}
    </>
  )
}
