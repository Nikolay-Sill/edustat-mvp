import { lazy, Suspense, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter, Navigate, NavLink, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { App, Badge, Button, ConfigProvider, Form, Input } from 'antd'
import ruRU from 'antd/locale/ru_RU'
import {
  ArrowRightOutlined,
  BellOutlined,
  BarChartOutlined,
  TeamOutlined,
  LogoutOutlined,
  UserOutlined,
  LockOutlined,
  FolderOpenOutlined,
  ControlOutlined,
  HistoryOutlined,
  SyncOutlined,
  CalculatorOutlined,
} from '@ant-design/icons'
import { QueryClient, QueryClientProvider, useMutation } from '@tanstack/react-query'
import { api, useNotices, useProfile } from './api'
import { Feedback } from './common'

import mark from '../mark.svg'
import './style.css'

const Risks = lazy(() => import('./Risks').then((m) => ({ default: m.Risks })))
const StudentSearch = lazy(() => import('./Risks').then((m) => ({ default: m.StudentSearch })))
const Admin = lazy(() => import('./Admin'))
const CaseList = lazy(() => import('./Cases').then((m) => ({ default: m.CaseList })))
const CaseCard = lazy(() => import('./Cases').then((m) => ({ default: m.CaseCard })))
const Notices = lazy(() => import('./Cases').then((m) => ({ default: m.Notices })))
const ReportPage = lazy(() => import('./Reports').then((m) => ({ default: m.ReportPage })))
const Dashboard = lazy(() => import('./Dashboard'))
const client = new QueryClient({
  defaultOptions: { queries: { retry: false, staleTime: 10000, refetchOnWindowFocus: false } },
})
function Brand() {
  return (
    <div className="brand">
      <img src={mark} width="38" alt="" />
      EduStat
    </div>
  )
}

function Login({ done }: { done: (name: string) => void }) {
  const login = useMutation({
    gcTime: 0,
    mutationFn: (body: { login: string; password: string }) =>
      api<{ access_token: string }>('/auth/login', 'POST', body),
    onSuccess: (result, body) => {
      sessionStorage.setItem('access', result.access_token)
      sessionStorage.setItem('login', body.login)
      done(body.login)
    },
  })
  return (
    <div className="login">
      <div className="loginBox">
        <Brand />
        <h1>Вход в систему</h1>
        <p>Аналитика успеваемости обучающихся</p>
        <Form layout="vertical" requiredMark={false} onFinish={login.mutate}>
          <Form.Item label="Логин" name="login" rules={[{ required: true, message: 'Укажите логин' }]}>
            <Input prefix={<UserOutlined />} autoComplete="username" autoFocus />
          </Form.Item>
          <Form.Item label="Пароль" name="password" rules={[{ required: true, message: 'Введите пароль' }]}>
            <Input.Password prefix={<LockOutlined />} autoComplete="current-password" />
          </Form.Item>
          <Feedback error={login.error} />
          <Button block type="primary" htmlType="submit" loading={login.isPending}>
            Войти <ArrowRightOutlined />
          </Button>
        </Form>
      </div>
    </div>
  )
}
function Shell({ logout }: { logout: () => void }) {
  const profile = useProfile()
  const notifications = useNotices(true)
  const path = useLocation().pathname
  if (!profile.data || profile.error)
    return (
      <main>
        <Feedback loading={profile.isLoading} error={profile.error} />
        {profile.error && (
          <div className="row">
            <Button onClick={() => profile.refetch()}>Повторить</Button>
            <Button onClick={logout}>Выйти</Button>
          </div>
        )}
      </main>
    )
  const { permissions, full_name, case_statuses, role } = profile.data
  const menu = [
    {
      to: '/risk-groups',
      label: 'Группа риска',
      icon: <TeamOutlined />,
      permission: 'risk_groups.read',
      element: <Risks />,
    },
    {
      to: '/risk-cases',
      label: 'Случаи риска',
      icon: <FolderOpenOutlined />,
      permission: 'risk_cases.read',
      element: <CaseList filterStatuses={case_statuses} />,
    },
    {
      to: '/groups',
      label: 'Дашборд',
      icon: <BarChartOutlined />,
      permission: 'metrics.read',
      element: <Dashboard />,
    },
    {
      to: '/admin',
      label: 'Управление',
      icon: <ControlOutlined />,
      permission: 'sync.read',
      element: <Admin section="overview" permissions={permissions} />,
    },
    {
      to: '/admin/sync',
      label: 'Синхронизация',
      icon: <SyncOutlined />,
      permission: 'sync.create',
      element: <Admin section="sync" permissions={permissions} />,
    },
    {
      to: '/admin/history',
      label: 'Журнал',
      icon: <HistoryOutlined />,
      permission: 'sync.read',
      element: <Admin section="history" permissions={permissions} />,
    },
    {
      to: '/admin/recalculate',
      label: 'Пересчёт',
      icon: <CalculatorOutlined />,
      permission: 'predictions.recalculate',
      element: <Admin section="recalculate" permissions={permissions} />,
    },
    {
      to: '/notifications',
      label: 'Уведомления',
      icon: <BellOutlined />,
      permission: 'notifications.read',
      element: <Notices />,
    },
  ].filter((item) => permissions.includes(item.permission))
  const roleName = { TEACHER: 'Преподаватель', DEAN_OFFICE: 'Деканат', ADMIN: 'Администратор' }[role]
  return (
    <div className="shell">
      <aside>
        <Brand />
        <nav>
          {menu.map((item) => (
            <NavLink key={item.to} to={item.to} end={item.to === '/admin'} aria-label={item.label}>
              {item.icon}
              {item.label}
              {item.to === '/notifications' && (
                <Badge color="#008578" count={notifications.data?.items.length} />
              )}
            </NavLink>
          ))}
        </nav>
        <div className="user">
          <span>{full_name.slice(0, 1)}</span>
          <div title={full_name}>
            <strong>{full_name}</strong>
            <small>{roleName}</small>
          </div>
          <Button type="text" title="Выйти" aria-label="Выйти" icon={<LogoutOutlined />} onClick={logout} />
        </div>
      </aside>
      <div className="content">
        <header>
          {permissions.includes('students.read') ? (
            <Suspense fallback={null}>
              <StudentSearch />
            </Suspense>
          ) : (
            <strong>
              {roleName} · {full_name}
            </strong>
          )}
          <NavLink to="/notifications" aria-label="Открыть уведомления">
            <Badge dot={!!notifications.data?.items.length}>
              <BellOutlined />
            </Badge>
          </NavLink>
        </header>
        <main>
          <Suspense fallback={<Feedback loading />}>
            <Routes>
              {menu.map((item) => (
                <Route key={item.to} path={item.to} element={item.element} />
              ))}
              {permissions.includes('metrics.read') && (
                <Route path="/groups/:id/dashboard" element={<Dashboard />} />
              )}
              {permissions.includes('risk_cases.read') && (
                <Route path="/risk-cases/:id" element={<CaseCard key={path} />} />
              )}
              {permissions.includes('reports.create') && (
                <Route path="/reports/:id" element={<ReportPage />} />
              )}
              <Route path="*" element={<Navigate to={menu[0].to} replace />} />
            </Routes>
          </Suspense>
        </main>
      </div>
    </div>
  )
}
function Session() {
  const [user, setUser] = useState(sessionStorage.getItem('login'))
  const navigate = useNavigate(),
    location = useLocation()
  useEffect(() => {
    function expire() {
      client.clear()
      sessionStorage.removeItem('access')
      sessionStorage.removeItem('login')
      setUser(null)
    }
    window.addEventListener('expired', expire)
    return () => window.removeEventListener('expired', expire)
  }, [])
  if (!user && location.pathname !== '/login')
    return <Navigate replace to="/login" state={{ from: location.pathname + location.search }} />
  if (!user)
    return (
      <Login
        done={(name) => {
          setUser(name)
          navigate(location.state?.from || '/', { replace: true })
        }}
      />
    )
  return (
    <Shell
      logout={() => {
        window.dispatchEvent(new Event('expired'))
        navigate('/login', { replace: true })
      }}
    />
  )
}
createRoot(document.getElementById('root')!).render(
  <ConfigProvider
    locale={ruRU}
    theme={{
      token: {
        colorPrimary: '#08786b',
        colorText: '#172c3c',
        colorTextSecondary: '#627387',
        colorTextPlaceholder: '#627387',
        colorBorder: '#dce3e9',
        borderRadius: 9,
        controlHeight: 40,
        fontFamily: '"Segoe UI", Arial, sans-serif',
      },
      components: { Table: { headerBg: '#f6f8fa', headerColor: '#526779', headerSplitColor: 'transparent' } },
    }}
  >
    <App>
      <QueryClientProvider client={client}>
        <BrowserRouter>
          <Session />
        </BrowserRouter>
      </QueryClientProvider>
    </App>
  </ConfigProvider>,
)
