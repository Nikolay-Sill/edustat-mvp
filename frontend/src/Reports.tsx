import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useParams } from 'react-router-dom'
import { Button, DatePicker, Form, Modal, Select, Spin } from 'antd'
import { FileExcelOutlined, DownloadOutlined, CheckCircleFilled } from '@ant-design/icons'
import { api, dateText, request, type Filters, type Report, useProfile, useGroups, useSubjects } from './api'
import { Feedback } from './common'

const titles: Record<string, string> = {
  RISK_SUMMARY: 'Сводка по группе риска',
  GROUP_PERFORMANCE: 'Успеваемость группы',
}
type Order = {
  report_type: string
  group_ids?: number[]
  subject_ids?: number[]
  period?: { format: (s: string) => string }[]
}

export function OrderReport(props: Filters & { performance?: boolean }) {
  const profile = useProfile()
  return profile.data?.permissions.includes('reports.create') ? <OrderModal {...props} /> : null
}

function OrderModal({ group_id, subject_id, performance = false }: Filters & { performance?: boolean }) {
  const [open, setOpen] = useState(false)
  const groups = useGroups(),
    subjects = useSubjects()
  const order = useMutation({
    mutationFn: (v: Order) =>
      api<Report>('/reports', 'POST', {
        report_type: v.report_type,
        format: 'XLSX',
        filters: {
          group_ids: v.group_ids,
          subject_ids: v.subject_ids,
          date_from: v.period?.[0]?.format('YYYY-MM-DD'),
          date_to: v.period?.[1]?.format('YYYY-MM-DD'),
        },
      }),
  })
  function close() {
    setOpen(false)
  }
  return (
    <>
      <Button
        icon={<FileExcelOutlined />}
        type="primary"
        onClick={() => {
          order.reset()
          setOpen(true)
        }}
      >
        Сформировать отчёт
      </Button>
      <Modal open={open} destroyOnHidden onCancel={close} title="Отчёт Excel" footer={null}>
        {order.data ? (
          <>
            <p>Отчёт поставлен в очередь. Можно продолжить работу, уведомление придёт после завершения.</p>
            <Progress id={order.data.report_id} />
            <Button type="text" onClick={close}>
              Продолжить работу
            </Button>
          </>
        ) : (
          <Form<Order>
            layout="vertical"
            initialValues={{
              report_type: performance ? 'GROUP_PERFORMANCE' : 'RISK_SUMMARY',
              group_ids: group_id ? [group_id] : [],
              subject_ids: subject_id ? [subject_id] : [],
            }}
            onFinish={order.mutate}
          >
            <Form.Item label="Тип отчёта" name="report_type">
              <Select options={Object.entries(titles).map(([value, label]) => ({ value, label }))} />
            </Form.Item>
            <Form.Item label="Группы" name="group_ids">
              <Select
                mode="multiple"
                allowClear
                placeholder="Все доступные группы"
                showSearch={{ optionFilterProp: 'label' }}
                options={groups.data?.map((g) => ({ label: g.group_name, value: g.group_id }))}
              />
            </Form.Item>
            <Form.Item label="Дисциплины" name="subject_ids">
              <Select
                mode="multiple"
                allowClear
                placeholder="Все доступные дисциплины"
                showSearch={{ optionFilterProp: 'label' }}
                options={subjects.data?.items.map((s) => ({ label: s.subject_name, value: s.subject_id }))}
              />
            </Form.Item>
            <Form.Item noStyle shouldUpdate>
              {({ getFieldValue }) => (
                <Form.Item
                  name="period"
                  label={
                    getFieldValue('report_type') === 'RISK_SUMMARY'
                      ? 'Период прогнозов и случаев · UTC'
                      : 'Даты событий LMS · UTC'
                  }
                  extra={
                    getFieldValue('report_type') === 'RISK_SUMMARY'
                      ? 'Последние прогнозы за период, риски по группам и дисциплинам, факторы и случаи, открытые хотя бы день в этом периоде.'
                      : 'Оценки, выполнение заданий, активность и недельные графики. По умолчанию за восемь недель до даты среза.'
                  }
                >
                  <DatePicker.RangePicker style={{ width: '100%' }} format="DD.MM.YYYY" />
                </Form.Item>
              )}
            </Form.Item>
            <Feedback error={order.error || groups.error || subjects.error} />
            <div className="end">
              <Button onClick={close}>Отмена</Button>
              <Button type="primary" htmlType="submit" loading={order.isPending}>
                Сформировать
              </Button>
            </div>
          </Form>
        )}
      </Modal>
    </>
  )
}

function Progress({ id }: { id: string }) {
  const path = '/reports/' + id,
    cache = useQueryClient()
  const job = useQuery({
    queryKey: [path],
    queryFn: () => api<Report>(path),
    refetchInterval: (query) =>
      query.state.error || ['READY', 'FAILED'].includes(query.state.data?.status || '') ? false : 1500,
  })
  const report = job.data
  useEffect(() => {
    if (report?.status === 'READY') cache.invalidateQueries({ queryKey: ['/notifications'] })
  }, [report?.status, cache])
  const download = useMutation({
    mutationFn: async () => {
      const blob = await (await request(path + '/file')).blob()
      const link = document.createElement('a')
      link.href = URL.createObjectURL(blob)
      link.download = 'EduStat-' + id + '.xlsx'
      link.click()
      setTimeout(() => URL.revokeObjectURL(link.href), 10000)
    },
  })
  if (job.error) return <Feedback error={job.error} />
  if (report?.status === 'FAILED')
    return <p role="alert">Не удалось сформировать отчёт. Отправьте запрос повторно.</p>
  if (report?.status !== 'READY' || !report.ready_at)
    return (
      <div className="row">
        <Spin /> {report?.status === 'IN_PROGRESS' ? 'Формируем файл…' : 'В очереди'}
      </div>
    )
  const expires = new Date(Date.parse(report.ready_at) + 7 * 86400000).toISOString()
  return (
    <div className="ready">
      <h3>
        <CheckCircleFilled /> Отчёт готов
      </h3>
      <b>{titles[report.report_type]}</b>
      <p>
        Сформирован {dateText(report.ready_at)}
        <br />
        Доступен до {dateText(expires)}
      </p>
      <Button
        icon={<DownloadOutlined />}
        type="primary"
        loading={download.isPending}
        onClick={() => download.mutate()}
      >
        Скачать XLSX
      </Button>
      <Feedback error={download.error} />
    </div>
  )
}

export function ReportPage() {
  const { id } = useParams()
  return (
    <>
      <Link to="/notifications">← Уведомления</Link>
      <div className="title">
        <h1>Отчёт Excel</h1>
      </div>
      <section className="panel">
        <Progress id={id!} />
      </section>
    </>
  )
}
