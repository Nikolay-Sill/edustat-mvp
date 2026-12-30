import { useState } from 'react'
import { App, Button, Form, Input, Select, Switch } from 'antd'
import { ArrowLeftOutlined, CheckOutlined, FileExcelOutlined, BellOutlined } from '@ant-design/icons'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Link, useLocation, useParams } from 'react-router-dom'
import {
  api,
  dateText,
  numberText,
  type Case,
  type Prediction,
  type Student,
  useData,
  useNotices,
  useSubjects,
} from './api'
import { BadgeLevel, Blank, Factors, Feedback, statuses } from './common'
import { OrderReport } from './Reports'

export function CaseCard() {
  const { id } = useParams(),
    path = '/risk-cases/' + id,
    location = useLocation()
  const query = useData<Case>(path)
  const item = query.data
  const person = useData<Student>('/students/' + item?.student_id, {}, !!item)
  const subjects = useSubjects(person.data?.group_id)
  const predictions = useData<{ items: Prediction[] }>(
    '/students/' + item?.student_id + '/predictions',
    { subject_id: item?.subject_id, only_last: false },
    !!item,
  )
  const forecast = predictions.data?.items.find((p) => p.prediction_id === item?.prediction_id)
  const [form] = Form.useForm(),
    target = Form.useWatch('status', form)
  const { message } = App.useApp(),
    cache = useQueryClient()
  const save = useMutation({
    mutationFn: (body: Partial<Case>) => api<Case>(path, 'PATCH', body),
    onSuccess: (updated) => {
      cache.setQueryData([path, {}], updated)
      cache.invalidateQueries({ queryKey: ['/risk-groups'] })
      form.resetFields()
      message.success('Изменения сохранены')
    },
  })
  const needsComment = target === 'ESCALATED' || target === 'FALSE_POSITIVE' || item?.status === 'ESCALATED'
  if (!item) return <Feedback error={query.error} loading={query.isLoading} />
  const subject = subjects.data?.items.find((s) => s.subject_id === item.subject_id)?.subject_name
  return (
    <>
      <Link to={location.state?.back || '/risk-groups'}>
        <ArrowLeftOutlined /> Группа риска
      </Link>
      <div className="title">
        <div>
          <h1>Случай №{id}</h1>
          <p>
            Открыт {dateText(item.created_at)} {item.closed_at && ' · Закрыт ' + dateText(item.closed_at)}
          </p>
        </div>
        {person.data && <OrderReport group_id={person.data.group_id} subject_id={item.subject_id} />}
      </div>
      <Feedback error={query.error || person.error || subjects.error || predictions.error} />
      <div className="two">
        <section className="panel">
          <h2>{person.data?.full_name}</h2>
          <p>
            {person.data?.group_name} · {subject}
          </p>
          {forecast && (
            <>
              <div className="riskHero">
                <div>
                  <small>Вероятность задолженности</small>
                  <strong>{numberText(forecast.risk_probability * 100)} %</strong>
                </div>
                <BadgeLevel value={forecast.risk_level} />
              </div>
              <h3>Факторы прогноза</h3>
              <Factors items={forecast.top_factors} />
              <p>Расчёт от {dateText(forecast.created_at)}</p>
            </>
          )}
        </section>
        <section className="panel">
          <div className="split">
            <h2>Работа со случаем</h2>
            <span className="status">{statuses[item.status]}</span>
          </div>
          {item.measure && <p>Мера поддержки · {item.measure}</p>}
          {item.comment && <p>Комментарий · {item.comment}</p>}
          {item.dean_decision && <p>Решение деканата · {item.dean_decision}</p>}
          {!!item.allowed_transitions.length && (
            <Form form={form} layout="vertical" onFinish={save.mutate}>
              <Form.Item
                label="Новый статус"
                name="status"
                rules={[{ required: true, message: 'Выберите статус' }]}
              >
                <Select
                  placeholder="Выберите статус"
                  options={item.allowed_transitions.map((value) => ({ value, label: statuses[value] }))}
                />
              </Form.Item>
              {item.status !== 'ESCALATED' && (
                <Form.Item name="measure" label="Мера поддержки">
                  <Input placeholder="Например, индивидуальная консультация" maxLength={255} />
                </Form.Item>
              )}
              <Form.Item
                name="comment"
                label={item.status === 'ESCALATED' ? 'Решение деканата' : 'Комментарий'}
                rules={[{ required: needsComment, whitespace: true, message: 'Введите обоснование' }]}
              >
                <Input.TextArea rows={4} maxLength={2000} />
              </Form.Item>
              <Button type="primary" htmlType="submit" loading={save.isPending}>
                Сохранить изменения
              </Button>
            </Form>
          )}
          {save.error && (
            <>
              <Feedback error={save.error} />
              <Button
                onClick={() => {
                  save.reset()
                  query.refetch()
                }}
              >
                Обновить карточку
              </Button>
            </>
          )}
        </section>
      </div>
    </>
  )
}

export function Notices() {
  const [unread, setUnread] = useState(false)
  const notices = useNotices(unread),
    cache = useQueryClient()
  const read = useMutation({
    mutationFn: (id: number) => api('/notifications/' + id, 'PATCH', { is_read: true }),
    onSuccess: () => cache.invalidateQueries({ queryKey: ['/notifications'] }),
  })
  return (
    <>
      <div className="title">
        <h1>Уведомления</h1>
        <label className="row">
          <Switch checked={unread} onChange={setUnread} />
          Только непрочитанные
        </label>
      </div>
      <Feedback loading={notices.isLoading} error={notices.error || read.error} />
      {notices.data?.items.length === 0 && (
        <section className="panel">
          <Blank text="Нет уведомлений" />
        </section>
      )}
      {notices.data?.items.map((n) => (
        <section key={n.notification_id} className={'panel notice ' + (n.is_read ? '' : 'unread')}>
          <span className="tile">{n.type === 'REPORT_READY' ? <FileExcelOutlined /> : <BellOutlined />}</span>
          <div>
            <h3>{n.title}</h3>
            <small>
              {n.body} · {dateText(n.created_at)}
            </small>
          </div>
          <div className="row">
            {n.link && /^\/(risk-cases|reports)\/[0-9a-f-]+$/i.test(n.link) && (
              <Link to={n.link}>{n.type === 'REPORT_READY' ? 'Открыть отчёт' : 'Открыть случай'}</Link>
            )}
            {!n.is_read && (
              <Button
                icon={<CheckOutlined />}
                loading={read.isPending && read.variables === n.notification_id}
                onClick={() => read.mutate(n.notification_id)}
              >
                Прочитано
              </Button>
            )}
          </div>
        </section>
      ))}
    </>
  )
}
