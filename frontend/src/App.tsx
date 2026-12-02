import { useEffect, useState, type ReactNode } from 'react'
import { BrowserRouter, Navigate, NavLink, Route, Routes, useLocation } from 'react-router-dom'
import {
  Activity, BookOpen, Building2, ClipboardCheck, FileStack, FileText, LayoutDashboard, LogOut, Mail, MessageSquare,
  PlayCircle, Settings as SettingsIcon, ShieldCheck, UploadCloud,
} from 'lucide-react'
import { AuthProvider, useAuth } from './auth'
import { api } from './api'
import { Button, Spinner, cx, inputCls, titleCase } from './components/ui'
import Overview from './pages/Overview'
import Process from './pages/Process'
import Invoices from './pages/Invoices'
import InvoiceDetail from './pages/InvoiceDetail'
import Reviews from './pages/Reviews'
import Emails from './pages/Emails'
import { PODetail, POList } from './pages/PurchaseOrders'
import { VendorDetail, VendorList } from './pages/Vendors'
import Communications from './pages/Communications'
import Audit from './pages/Audit'
import Settings from './pages/Settings'
import Demo from './pages/Demo'

const NAV: { to: string; label: string; icon: ReactNode; group: string }[] = [
  { to: '/', label: 'Overview', icon: <LayoutDashboard size={16} />, group: 'Operate' },
  { to: '/process', label: 'Process invoices', icon: <UploadCloud size={16} />, group: 'Operate' },
  { to: '/invoices', label: 'Invoices', icon: <FileText size={16} />, group: 'Operate' },
  { to: '/reviews', label: 'Review queue', icon: <ClipboardCheck size={16} />, group: 'Operate' },
  { to: '/emails', label: 'Email inbox', icon: <Mail size={16} />, group: 'Operate' },
  { to: '/communications', label: 'Vendor messages', icon: <MessageSquare size={16} />, group: 'Operate' },
  { to: '/pos', label: 'Purchase orders', icon: <FileStack size={16} />, group: 'Procurement' },
  { to: '/vendors', label: 'Vendors', icon: <Building2 size={16} />, group: 'Procurement' },
  { to: '/audit', label: 'Audit trail', icon: <ShieldCheck size={16} />, group: 'Governance' },
  { to: '/settings', label: 'Rules & settings', icon: <SettingsIcon size={16} />, group: 'Governance' },
  { to: '/demo', label: 'Demo center', icon: <PlayCircle size={16} />, group: 'Demo' },
]

function Shell({ children }: { children: ReactNode }) {
  const { user, logout } = useAuth()
  const [counts, setCounts] = useState<{ reviews: number; drafts: number; inflight: number }>({ reviews: 0, drafts: 0, inflight: 0 })
  const loc = useLocation()
  useEffect(() => {
    const load = () =>
      api.get<{ kpis: { open_reviews: number; in_flight: number } }>('/api/dashboard').then((d) =>
        api.get<unknown[]>('/api/communications?status=PENDING_APPROVAL').then((c) =>
          setCounts({ reviews: d.kpis.open_reviews, inflight: d.kpis.in_flight, drafts: c.length }))).catch(() => {})
    load()
    const id = window.setInterval(load, 5000)
    return () => window.clearInterval(id)
  }, [loc.pathname])
  const groups = [...new Set(NAV.map((n) => n.group))]
  return (
    <div className="flex h-full">
      <aside className="hidden w-60 shrink-0 flex-col border-r border-slate-200 bg-white md:flex">
        <div className="flex items-center gap-2.5 px-5 py-4">
          <img src="/favicon.svg" alt="" className="h-8 w-8" />
          <div>
            <p className="text-sm font-semibold leading-tight text-slate-900">InvoiceIQ</p>
            <p className="text-[11px] leading-tight text-slate-500">Accounts payable automation</p>
          </div>
        </div>
        <nav className="flex-1 overflow-y-auto px-3 pb-4" aria-label="Main">
          {groups.map((g) => (
            <div key={g} className="mt-3">
              <p className="px-2 pb-1 text-[10px] font-semibold uppercase tracking-wider text-slate-400">{g}</p>
              {NAV.filter((n) => n.group === g).map((n) => (
                <NavLink key={n.to} to={n.to} end={n.to === '/'}
                  className={({ isActive }) => cx('flex items-center justify-between rounded-lg px-2 py-1.5 text-sm transition',
                    isActive ? 'bg-indigo-50 font-medium text-indigo-700' : 'text-slate-600 hover:bg-slate-50 hover:text-slate-900')}>
                  <span className="flex items-center gap-2.5">{n.icon}{n.label}</span>
                  {n.to === '/reviews' && counts.reviews > 0 && <span className="rounded-full bg-amber-100 px-1.5 text-[11px] font-semibold text-amber-800 num">{counts.reviews}</span>}
                  {n.to === '/communications' && counts.drafts > 0 && <span className="rounded-full bg-slate-100 px-1.5 text-[11px] font-semibold text-slate-600 num">{counts.drafts}</span>}
                  {n.to === '/process' && counts.inflight > 0 && <span className="flex items-center gap-1 rounded-full bg-indigo-100 px-1.5 text-[11px] font-semibold text-indigo-700 num"><Activity size={10} />{counts.inflight}</span>}
                </NavLink>
              ))}
            </div>
          ))}
        </nav>
        <div className="border-t border-slate-200 p-3">
          <div className="flex items-center gap-2.5 rounded-lg px-2 py-1.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-full bg-indigo-100 text-xs font-semibold text-indigo-700">
              {user?.name.split(' ').map((p) => p[0]).slice(0, 2).join('')}
            </div>
            <div className="min-w-0 flex-1">
              <p className="truncate text-xs font-medium text-slate-800">{user?.name}</p>
              <p className="text-[11px] text-slate-500">{titleCase(user?.role)}</p>
            </div>
            <button onClick={logout} className="rounded p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700" aria-label="Sign out" title="Sign out"><LogOut size={15} /></button>
          </div>
        </div>
      </aside>
      <main className="min-w-0 flex-1 overflow-y-auto">
        <div className="mx-auto max-w-[1400px] px-4 py-6 sm:px-6 lg:px-8">{children}</div>
      </main>
    </div>
  )
}

function Login() {
  const { login } = useAuth()
  const [email, setEmail] = useState('manager@invoiceiq.demo')
  const [password, setPassword] = useState('')
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [accounts, setAccounts] = useState<{ email: string; name: string; role: string; password: string }[]>([])
  useEffect(() => { api.get<typeof accounts>('/api/auth/demo-accounts').then(setAccounts).catch(() => {}) }, [])
  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setErr(null)
    try { await login(email, password) } catch (x) { setErr((x as Error).message) } finally { setBusy(false) }
  }
  return (
    <div className="grid min-h-full lg:grid-cols-2">
      <div className="hidden flex-col justify-between bg-gradient-to-br from-indigo-700 via-indigo-600 to-violet-600 p-12 text-white lg:flex">
        <div className="flex items-center gap-2.5"><img src="/favicon.svg" className="h-9 w-9 rounded-lg ring-2 ring-white/30" alt="" /><span className="text-lg font-semibold">InvoiceIQ</span></div>
        <div>
          <h2 className="text-3xl font-semibold leading-tight">From vendor PDF to an explainable payment decision — in seconds.</h2>
          <ul className="mt-6 space-y-2 text-sm text-indigo-100">
            <li>• Email &amp; upload intake, native-text + OCR extraction</li>
            <li>• PO matching with cumulative balance and tolerance controls</li>
            <li>• Duplicate &amp; bank-change fraud signals, human review with audit trail</li>
            <li>• Every decision traced to deterministic, versioned rules</li>
          </ul>
        </div>
        <p className="text-xs text-indigo-200">Synthetic demo data · no real payments are executed</p>
      </div>
      <div className="flex items-center justify-center p-6">
        <form onSubmit={submit} className="w-full max-w-sm">
          <h1 className="text-xl font-semibold text-slate-900">Sign in</h1>
          <p className="mt-1 text-sm text-slate-500">Accounts payable workspace</p>
          <div className="mt-6 space-y-3">
            <input className={inputCls} type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="Email" aria-label="Email" required />
            <input className={inputCls} type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} placeholder="Password" aria-label="Password" required />
            {err && <p className="text-sm text-rose-600">{err}</p>}
            <Button variant="primary" className="w-full" loading={busy} type="submit">Sign in</Button>
          </div>
          {accounts.length > 0 && (
            <div className="mt-8 rounded-lg border border-dashed border-slate-300 p-3">
              <p className="mb-2 text-xs font-medium text-slate-500"><BookOpen size={12} className="mr-1 inline" />Demo accounts (demo environment only)</p>
              <div className="space-y-1">
                {accounts.map((a) => (
                  <button type="button" key={a.email} onClick={() => { setEmail(a.email); setPassword(a.password) }}
                    className="flex w-full items-center justify-between rounded px-2 py-1 text-left text-xs hover:bg-slate-50">
                    <span className="text-slate-700">{a.name}</span><span className="text-slate-400">{titleCase(a.role)}</span>
                  </button>
                ))}
              </div>
            </div>
          )}
        </form>
      </div>
    </div>
  )
}

function Gate() {
  const { user, loading } = useAuth()
  if (loading) return <Spinner />
  if (!user) return <Login />
  return (
    <Shell>
      <Routes>
        <Route path="/" element={<Overview />} />
        <Route path="/process" element={<Process />} />
        <Route path="/invoices" element={<Invoices />} />
        <Route path="/invoices/:id" element={<InvoiceDetail />} />
        <Route path="/reviews" element={<Reviews />} />
        <Route path="/emails" element={<Emails />} />
        <Route path="/communications" element={<Communications />} />
        <Route path="/pos" element={<POList />} />
        <Route path="/pos/:id" element={<PODetail />} />
        <Route path="/vendors" element={<VendorList />} />
        <Route path="/vendors/:id" element={<VendorDetail />} />
        <Route path="/audit" element={<Audit />} />
        <Route path="/settings" element={<Settings />} />
        <Route path="/demo" element={<Demo />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </Shell>
  )
}

export default function App() {
  return (
    <BrowserRouter>
      <AuthProvider>
        <Gate />
      </AuthProvider>
    </BrowserRouter>
  )
}
