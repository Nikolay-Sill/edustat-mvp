import { useEffect, useState } from 'react'
import { Button, Drawer, Input, Select, Table, Tooltip } from 'antd'
import { SearchOutlined, ReloadOutlined, ArrowRightOutlined, BarChartOutlined } from '@ant-design/icons'
import { Link, useSearchParams } from 'react-router-dom'
import {
  dateText,
  numberText,
  type Prediction,
  type Page,
  type Student,
  type Risk,
  useData,
  useSubjects,
} from './api'
import { BadgeLevel, Blank, Factors, Feedback, GroupFilters, levels } from './common'
import { OrderReport } from './Reports'

export function StudentSearch() {
  const [text, setText] = useState(''),
    [term, setTerm] = useState(''),
    [student, setStudent] = useState<Student>()
  const [page, setPage] = useState(1)
  useEffect(() => {
    const timer = setTimeout(() => {
      setTerm(text.trim())
      setPage(1)
    }, 300)
    return () => clearTimeout(timer)
  }, [text])
  const search = useData<Page<Student>>('/students', { search: term, size: 8, page }, term.length >= 3)
  const forecast = useData<{ items: Prediction[] }>(
    '/students/' + student?.student_id + '/predictions',
    {},
    !!student,
  )
  const subjects = useSubjects(student?.group_id)
  const [open, setOpen] = useState(false)
  return (
    <div
      className="search"
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget)) setOpen(false)
      }}
    >
      <Input
        allowClear
        prefix={<SearchOutlined />}
        placeholder="Поиск студента по ФИО или e-mail"
        variant="borderless"
        value={text}
        onChange={(e) => {
          setText(e.target.value)
          setOpen(true)
        }}
        onFocus={() => setOpen(true)}
        onPressEnter={() => setOpen(true)}
        onKeyDown={(e) => {
          if (e.key === 'Escape') setOpen(false)
        }}
      />
      {open && text && (
        <div className="options panel">
          {text.trim().length < 3 ? (
            'Введите минимум три символа'
          ) : term !== text.trim() ? (
            'Поиск…'
          ) : (
            <>
              <Feedback error={search.error} loading={search.isLoading} />
              {search.data?.items.map((s) => (
                <button
                  key={s.student_id}
                  onClick={() => {
                    setStudent(s)
                    setOpen(false)
                    setText('')
                  }}
                >
                  <b>{s.full_name}</b>
                  <small>
                    {s.group_name} · {s.email}
                  </small>
                </button>
              ))}
              {search.data?.total_elements === 0 && 'Студенты не найдены'}
              {search.data && search.data.total_pages > 1 && (
                <div className="row">
                  <Button disabled={page === 1} onClick={() => setPage(page - 1)}>
                    Назад
                  </Button>
                  {page} / {search.data.total_pages}
                  <Button disabled={page === search.data.total_pages} onClick={() => setPage(page + 1)}>
                    Далее
                  </Button>
                </div>
              )}
            </>
          )}
        </div>
      )}
      <Drawer open={!!student} onClose={() => setStudent(undefined)} title="Студент" size={480}>
        <h2>{student?.full_name}</h2>
        <p>
          {student?.group_name} · {student?.email}
        </p>
        <Feedback loading={forecast.isLoading} error={forecast.error || subjects.error} />
        {forecast.data?.items.map((p) => (
          <section className="panel" key={p.prediction_id}>
            <h3>{subjects.data?.items.find((s) => s.subject_id === p.subject_id)?.subject_name}</h3>
            <div className="row">
              <BadgeLevel value={p.risk_level} />
              <b>{numberText(p.risk_probability * 100)} %</b>
            </div>
            <p>{dateText(p.created_at)}</p>
            <Factors items={p.top_factors} />
          </section>
        ))}
        {forecast.data?.items.length === 0 && <Blank text="Прогнозов пока нет" />}
      </Drawer>
    </div>
  )
}

export function Risks() {
  const [params, setParams] = useSearchParams()
  const filters = {
    group_id: Number(params.get('group_id')) || undefined,
    subject_id: Number(params.get('subject_id')) || undefined,
  }
  const risk_level = params.get('risk_level') || undefined,
    sort = params.get('sort') || 'risk_probability_desc',
    page = Number(params.get('page')) || 1
  const list = useData<Page<Risk>>('/risk-groups', { ...filters, risk_level, sort, page, size: 12 })
  function change(values: Record<string, string | number | undefined>) {
    const next = new URLSearchParams(params)
    next.delete('page')
    Object.entries(values).forEach(([key, value]) =>
      value ? next.set(key, String(value)) : next.delete(key),
    )
    setParams(next, { replace: true })
  }
  return (
    <>
      <div className="title">
        <div>
          <h1>Группа риска</h1>
          <p>Последние прогнозы по студентам и дисциплинам</p>
        </div>
        <div className="row">
          <Link
            to={
              filters.group_id
                ? '/groups/' +
                  filters.group_id +
                  '/dashboard' +
                  (filters.subject_id ? '?subject_id=' + filters.subject_id : '')
                : '/groups'
            }
          >
            <Button icon={<BarChartOutlined />}>Дашборд</Button>
          </Link>
          <OrderReport {...filters} />
        </div>
      </div>
      <section className="panel tableBox">
        <div className="filters">
          <GroupFilters value={filters} onChange={(f) => change({ subject_id: undefined, ...f })} />
          <Select
            aria-label="Уровень риска"
            value={risk_level}
            allowClear
            placeholder="Все уровни риска"
            options={Object.entries(levels).map(([value, label]) => ({ value, label }))}
            onChange={(value) => change({ risk_level: value })}
          />
          <Select
            aria-label="Сортировка"
            value={sort}
            onChange={(value) => change({ sort: value })}
            options={[
              { value: 'risk_probability_desc', label: 'Сначала высокий риск' },
              { value: 'full_name_asc', label: 'По ФИО от А до Я' },
            ]}
          />
          <Tooltip title="Сбросить фильтры">
            <Button aria-label="Сбросить фильтры" icon={<ReloadOutlined />} onClick={() => setParams({})} />
          </Tooltip>
        </div>
        <Feedback error={list.error} />
        {!list.error && (
          <Table<Risk>
            scroll={{ x: 865 }}
            dataSource={list.data?.items}
            loading={list.isLoading}
            rowKey={(r) => r.student_id + '-' + r.subject_id}
            locale={{ emptyText: <Blank text="По этим условиям прогнозов нет" /> }}
            expandable={{
              expandedRowRender: (r) => (
                <div className="details">
                  <h3>Факторы прогноза</h3>
                  <Factors items={r.top_factors} />
                </div>
              ),
            }}
            pagination={{
              current: page,
              pageSize: 12,
              total: list.data?.total_elements,
              showSizeChanger: false,
              showTotal: (n) => 'Всего прогнозов · ' + n,
              onChange: (n) => change({ page: n }),
            }}
            columns={[
              {
                title: 'Студент',
                dataIndex: 'full_name',
                render: (v, r) => (
                  <div className="student">
                    <b>{v}</b>
                    <small>{r.group_name}</small>
                  </div>
                ),
              },
              { title: 'Дисциплина', dataIndex: 'subject_name', width: '22%' },
              {
                title: 'Вероятность',
                width: 135,
                render: (_, r) => (
                  <div className={'prob ' + r.risk_level}>
                    {numberText(r.risk_probability * 100)} %
                    <div>
                      <i style={{ width: r.risk_probability * 100 + '%' }} />
                    </div>
                  </div>
                ),
              },
              { title: 'Уровень', width: 136, render: (_, r) => <BadgeLevel value={r.risk_level} /> },
              { title: 'Дата расчёта', width: 151, render: (_, r) => dateText(r.calculated_at) },
              {
                title: 'Случай',
                width: 124,
                render: (_, r) =>
                  r.risk_case_id ? (
                    <Link state={{ back: '/risk-groups?' + params }} to={'/risk-cases/' + r.risk_case_id}>
                      Открыть <ArrowRightOutlined aria-hidden="true" />
                    </Link>
                  ) : (
                    '—'
                  ),
              },
            ]}
          />
        )}
      </section>
    </>
  )
}
