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
} from '@ant-design/icons'
import { QueryClient, QueryClientProvider, useMutation } from '@tanstack/react-query'
import { api, useNotices } from './api'
import { Feedback } from './common'

import mark from '../mark.svg'
import './style.css'

const Risks = lazy(() => import('./Risks').then((m) => ({ default: m.Risks })))
const StudentSearch = lazy(() => import('./Risks').then((m) => ({ default: m.StudentSearch })))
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
function Shell({ user, logout }: { user: string; logout: () => void }) {
  const notifications = useNotices(true)
  const path = useLocation().pathname
  return (
    <div className="shell">
      <aside>
        <Brand />
        <nav>
          <NavLink
            to="/risk-groups"
            className={({ isActive }) => (isActive || path.startsWith('/risk-cases/') ? 'active' : '')}
          >
            <TeamOutlined />
            Группа риска
          </NavLink>
          <NavLink to="/groups" aria-label="Дашборд" className={({ isActive }) => (isActive ? 'active' : '')}>
            <BarChartOutlined />
            Дашборд
          </NavLink>
          <NavLink to="/notifications" aria-label="Уведомления">
            <BellOutlined />
            Уведомления <Badge color="#008578" count={notifications.data?.items.length} />
          </NavLink>
        </nav>
        <div className="user">
          <span>{user.slice(0, 1).toUpperCase()}</span>
          <strong>{user}</strong>
          <Button type="text" title="Выйти" aria-label="Выйти" icon={<LogoutOutlined />} onClick={logout} />
        </div>
      </aside>
      <div className="content">
        <header>
          <Suspense fallback={null}>
            <StudentSearch />
          </Suspense>
          <NavLink to="/notifications" aria-label="Открыть уведомления">
            <Badge dot={!!notifications.data?.items.length}>
              <BellOutlined />
            </Badge>
          </NavLink>
        </header>
        <main>
          <Suspense fallback={<Feedback loading />}>
            <Routes>
              <Route path="/risk-groups" element={<Risks />} />
              <Route path="/groups" element={<Dashboard />} />
              <Route path="/groups/:id/dashboard" element={<Dashboard />} />
              <Route path="/risk-cases/:id" element={<CaseCard key={path} />} />
              <Route path="/notifications" element={<Notices />} />
              <Route path="/reports/:id" element={<ReportPage />} />
              <Route path="*" element={<Navigate to="/risk-groups" replace />} />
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
          navigate(location.state?.from || '/risk-groups', { replace: true })
        }}
      />
    )
  return (
    <Shell
      user={user}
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
