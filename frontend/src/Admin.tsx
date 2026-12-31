import { useState } from 'react'
import { Alert, Button, Modal, Select, Table } from 'antd'
import { CalculatorOutlined, SyncOutlined, HistoryOutlined, ReloadOutlined } from '@ant-design/icons'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api, dateText, type Filters, type Page, useData, useGroups, useSubjects } from './api'
import { Blank, Feedback, GroupFilters } from './common'

type Section = 'overview' | 'sync' | 'history' | 'recalculate'
type Job = {
  sync_job_id: number
  lms_source: string
  status: 'RUNNING' | 'SUCCESS' | 'FAILED'
  records_loaded?: number
  started_at: string
  finished_at?: string
  error_message?: string
}
const labels = { RUNNING: 'Выполняется', SUCCESS: 'Завершена', FAILED: 'Ошибка' }
const titles = {
  overview: 'Администрирование',
  sync: 'Синхронизация с LMS',
  history: 'Журнал синхронизаций',
  recalculate: 'Пересчёт прогнозов',
}

function Indicator({ status }: { status: Job['status'] }) {
  return <span className={'status ' + status}>{labels[status]}</span>
}

function Synchronize({ latest }: { latest?: Job }) {
  const [confirm, setConfirm] = useState(false)
  const cache = useQueryClient()
  const sync = useMutation({
    mutationFn: () => api<Job>('/sync-jobs', 'POST', { lms_source: 'oulad' }),
    onSettled: () => {
      cache.invalidateQueries({ queryKey: ['/sync-jobs'] })
      setConfirm(false)
    },
  })
  const running = latest?.status === 'RUNNING' && Date.now() - Date.parse(latest.started_at) < 3600000
  return (
    <section className="panel adminTask">
      <h2>
        <SyncOutlined /> Синхронизация с LMS
      </h2>
      <p>
        Загрузить новые действия и результаты из OULAD. После успешной загрузки прогнозы пересчитаются
        автоматически.
      </p>
      {latest ? (
        <div className="lastJob">
          <div className="split">
            <strong>Последний запуск · №{latest.sync_job_id}</strong>
            <Indicator status={latest.status} />
          </div>
          <small>
            {dateText(latest.started_at)} · {latest.lms_source.toUpperCase()}
          </small>
          {latest.records_loaded !== undefined && (
            <span>Загружено записей · {latest.records_loaded.toLocaleString('ru-RU')}</span>
          )}
          {latest.error_message && <p role="alert">{latest.error_message}</p>}
        </div>
      ) : (
        <p>Синхронизаций пока нет</p>
      )}
      {sync.data && (
        <Alert
          showIcon
          type="info"
          title={'Принята заявка №' + sync.data.sync_job_id + ' · Статус доступен в журнале'}
        />
      )}
      <Feedback error={sync.error} />
      <Button
        type="primary"
        icon={<SyncOutlined spin={running} />}
        loading={sync.isPending}
        disabled={running}
        onClick={() => setConfirm(true)}
      >
        {running ? 'Идёт синхронизация' : 'Запустить синхронизацию'}
      </Button>
      <Modal
        title="Запустить синхронизацию?"
        open={confirm}
        onCancel={() => setConfirm(false)}
        onOk={() => sync.mutate()}
        okText="Запустить"
        cancelText="Отмена"
        confirmLoading={sync.isPending}
      >
        Новые данные из OULAD будут добавлены в систему. Операция выполняется в фоне.
      </Modal>
    </section>
  )
}

function Recalculate() {
  const [scope, setScope] = useState<Filters>({})
  const [confirm, setConfirm] = useState(false)
  const groups = useGroups(),
    subjects = useSubjects(scope.group_id)
  const recalc = useMutation({
    mutationFn: (body: Filters) => api<{ task_id: string }>('/predictions/recalculate', 'POST', body),
    onSettled: () => setConfirm(false),
  })
  return (
    <section className="panel adminTask">
      <h2>
        <CalculatorOutlined /> Пересчёт прогнозов
      </h2>
      <p>Выберите группу и дисциплину или оставьте оба поля пустыми для общего пересчёта.</p>
      <div className="scope">
        <GroupFilters
          value={scope}
          onChange={(value) => {
            setScope(value)
            recalc.reset()
          }}
        />
      </div>
      {recalc.data && (
        <Alert
          type="info"
          showIcon
          title="Задача на пересчёт принята"
          description={
            <>
              <code>{recalc.data.task_id}</code>
              <p>По этому идентификатору можно проверить результат в журнале сервера.</p>
            </>
          }
        />
      )}
      <Feedback error={recalc.error} />
      <Button icon={<CalculatorOutlined />} loading={recalc.isPending} onClick={() => setConfirm(true)}>
        Запустить пересчёт
      </Button>
      <Modal
        title="Запустить пересчёт прогнозов?"
        open={confirm}
        onCancel={() => setConfirm(false)}
        onOk={() => recalc.mutate(scope)}
        okText="Запустить"
        cancelText="Отмена"
        confirmLoading={recalc.isPending}
      >
        <p>
          {groups.data?.find((g) => g.group_id === scope.group_id)?.group_name || 'Все группы'} ·{' '}
          {subjects.data?.items.find((s) => s.subject_id === scope.subject_id)?.subject_name ||
            'Все дисциплины'}
        </p>
        <p>Новые прогнозы могут изменить случаи риска и создать уведомления.</p>
      </Modal>
    </section>
  )
}

function History({ compact }: { compact: boolean }) {
  const [page, setPage] = useState(1)
  const [status, setStatus] = useState<string>()
  const size = compact ? 5 : 12
  const jobs = useData<Page<Job>>('/sync-jobs', { page, size, status }, true, 5000)
  return (
    <>
      <div className="split journalHeader">
        {compact ? (
          <>
            <h2>
              <HistoryOutlined /> Последние синхронизации
            </h2>
            <Link to="/admin/history">Весь журнал →</Link>
          </>
        ) : (
          <>
            <Select
              aria-label="Статус синхронизации"
              placeholder="Все статусы"
              style={{ width: 208 }}
              allowClear
              value={status}
              options={Object.entries(labels).map(([value, label]) => ({ value, label }))}
              onChange={(value) => {
                setStatus(value)
                setPage(1)
              }}
            />
            <Button icon={<ReloadOutlined />} onClick={() => jobs.refetch()}>
              Обновить
            </Button>
          </>
        )}
      </div>
      <Feedback error={jobs.error} />
      <section className="panel tableBox">
        <Table<Job>
          loading={jobs.isLoading}
          rowKey="sync_job_id"
          dataSource={jobs.data?.items}
          scroll={{ x: 800 }}
          pagination={
            compact
              ? false
              : {
                  current: page,
                  pageSize: size,
                  onChange: setPage,
                  total: jobs.data?.total_elements,
                  showSizeChanger: false,
                }
          }
          locale={{ emptyText: <Blank text="Нет запусков" /> }}
          columns={[
            { title: '№', dataIndex: 'sync_job_id' },
            { title: 'Источник', dataIndex: 'lms_source', render: (v: string) => v.toUpperCase() },
            { title: 'Начало', render: (_, r) => dateText(r.started_at) },
            { title: 'Завершение', render: (_, r) => dateText(r.finished_at) },
            { title: 'Статус', render: (_, r) => <Indicator status={r.status} /> },
            { title: 'Загружено', render: (_, r) => r.records_loaded?.toLocaleString('ru-RU') ?? '—' },
            {
              title: 'Ошибка',
              width: '22%',
              render: (_, r) => (r.error_message ? <p>{r.error_message}</p> : '—'),
            },
          ]}
        />
      </section>
    </>
  )
}

export default function Admin({ section, permissions }: { section: Section; permissions: string[] }) {
  const overview = section === 'overview'
  const sync = (overview || section === 'sync') && permissions.includes('sync.create')
  const recalc = (overview || section === 'recalculate') && permissions.includes('predictions.recalculate')
  const history = (overview || section === 'history') && permissions.includes('sync.read')
  const latest = useData<Page<Job>>(
    '/sync-jobs',
    { page: 1, size: 1 },
    sync && permissions.includes('sync.read'),
    5000,
  )
  return (
    <>
      <div className="title">
        <div>
          <h1>{titles[section]}</h1>
          <p>
            {overview
              ? 'Загрузка учебных данных и управление прогнозами'
              : section === 'history'
                ? 'Журнал обновляется каждые пять секунд.'
                : 'Фоновые операции EduStat'}
          </p>
        </div>
        {!overview && <Link to="/admin">← Управление</Link>}
      </div>
      <Feedback error={latest.error} />
      {(sync || recalc) && (
        <div className={overview ? 'two tasks' : 'taskSingle'}>
          {sync && <Synchronize latest={latest.data?.items[0]} />}
          {recalc && <Recalculate />}
        </div>
      )}
      {history && <History key={section} compact={overview} />}
    </>
  )
}
