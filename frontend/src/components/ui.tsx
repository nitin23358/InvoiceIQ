import { useEffect, useState, type ButtonHTMLAttributes, type ReactNode } from 'react'
import { AlertTriangle, CheckCircle2, CircleSlash, Clock, Loader2, XCircle, Inbox } from 'lucide-react'

export function cx(...c: (string | false | null | undefined)[]) {
  return c.filter(Boolean).join(' ')
}

// ------------------------------------------------------------------ formatting
export function fmtMoney(v: string | number | null | undefined, cur?: string | null) {
  if (v === null || v === undefined || v === '') return '—'
  const n = Number(v)
  const c = cur || 'INR'
  try {
    return new Intl.NumberFormat(c === 'INR' ? 'en-IN' : 'en-US', { style: 'currency', currency: c, minimumFractionDigits: 2 }).format(n)
  } catch {
    return `${c} ${n.toFixed(2)}`
  }
}
export function fmtDate(v?: string | null) {
  if (!v) return '—'
  const d = new Date(v.length === 10 ? v + 'T00:00:00' : v + (v.endsWith('Z') || v.includes('+') ? '' : 'Z'))
  return d.toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' })
}
export function fmtDateTime(v?: string | null) {
  if (!v) return '—'
  const d = new Date(v + (v.endsWith('Z') || v.includes('+') ? '' : 'Z'))
  return d.toLocaleString('en-GB', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', second: '2-digit' })
}
export function fmtMs(ms?: number | null) {
  if (ms === null || ms === undefined) return '—'
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`
}
export function ago(v?: string | null) {
  if (!v) return ''
  const s = (Date.now() - new Date(v + (v.endsWith('Z') ? '' : 'Z')).getTime()) / 1000
  if (s < 60) return `${Math.max(0, Math.floor(s))}s ago`
  if (s < 3600) return `${Math.floor(s / 60)}m ago`
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`
  return `${Math.floor(s / 86400)}d ago`
}
const ACRONYMS: Record<string, string> = { Po: 'PO', Ocr: 'OCR', Llm: 'LLM', Imap: 'IMAP', Api: 'API', Eml: 'EML', Id: 'ID', Ifsc: 'IFSC' }
export const titleCase = (s?: string | null) =>
  s ? s.toLowerCase().replace(/_/g, ' ').replace(/\b\w+/g, (m) => { const w = m[0].toUpperCase() + m.slice(1); return ACRONYMS[w] ?? w }) : ''

// ------------------------------------------------------------------ badges
const DECISION: Record<string, { label: string; cls: string; icon: ReactNode }> = {
  APPROVED: { label: 'Approved', cls: 'bg-emerald-50 text-emerald-700 ring-emerald-600/20', icon: <CheckCircle2 size={13} /> },
  REVIEW_REQUIRED: { label: 'Needs review', cls: 'bg-amber-50 text-amber-800 ring-amber-600/25', icon: <AlertTriangle size={13} /> },
  REJECTED: { label: 'Rejected', cls: 'bg-rose-50 text-rose-700 ring-rose-600/20', icon: <XCircle size={13} /> },
  FAILED: { label: 'Failed', cls: 'bg-slate-100 text-slate-700 ring-slate-500/20', icon: <CircleSlash size={13} /> },
  PROCESSING: { label: 'Processing', cls: 'bg-indigo-50 text-indigo-700 ring-indigo-600/20', icon: <Loader2 size={13} className="animate-spin" /> },
  QUEUED: { label: 'Queued', cls: 'bg-sky-50 text-sky-700 ring-sky-600/20', icon: <Clock size={13} /> },
}

export function DecisionBadge({ inv, size = 'sm' }: { inv: { processing_status: string; effective_decision?: string | null; decision?: string | null; final_decision?: string | null }; size?: 'sm' | 'lg' }) {
  let key = inv.effective_decision || inv.decision || ''
  if (inv.processing_status === 'FAILED') key = 'FAILED'
  else if (inv.processing_status === 'PROCESSING') key = 'PROCESSING'
  else if (inv.processing_status === 'QUEUED') key = 'QUEUED'
  const d = DECISION[key] ?? DECISION.QUEUED
  return (
    <span className={cx('inline-flex items-center gap-1 rounded-full font-medium ring-1 ring-inset whitespace-nowrap', d.cls,
      size === 'lg' ? 'px-3 py-1 text-sm' : 'px-2 py-0.5 text-xs')}>
      {d.icon}
      {d.label}
      {inv.final_decision && <span className="opacity-60">· manual</span>}
    </span>
  )
}

const TONES: Record<string, string> = {
  gray: 'bg-slate-100 text-slate-700 ring-slate-500/20',
  green: 'bg-emerald-50 text-emerald-700 ring-emerald-600/20',
  amber: 'bg-amber-50 text-amber-800 ring-amber-600/25',
  red: 'bg-rose-50 text-rose-700 ring-rose-600/20',
  blue: 'bg-sky-50 text-sky-700 ring-sky-600/20',
  indigo: 'bg-indigo-50 text-indigo-700 ring-indigo-600/20',
  violet: 'bg-violet-50 text-violet-700 ring-violet-600/20',
}
export function Badge({ tone = 'gray', children, className }: { tone?: keyof typeof TONES | string; children: ReactNode; className?: string }) {
  return <span className={cx('inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] font-medium ring-1 ring-inset', TONES[tone] ?? TONES.gray, className)}>{children}</span>
}
export const severityTone = (s: string) => ({ BLOCK: 'red', REVIEW: 'amber', WARN: 'blue', INFO: 'gray' }[s] ?? 'gray')
export const sourceTone = (s: string) => ({ EMAIL: 'violet', UPLOAD: 'blue', API: 'indigo' }[s] ?? 'gray')

// ------------------------------------------------------------------ layout primitives
export function Card({ children, className, title, actions, pad = true }: { children: ReactNode; className?: string; title?: ReactNode; actions?: ReactNode; pad?: boolean }) {
  return (
    <section className={cx('rounded-xl border border-slate-200 bg-white shadow-sm', className)}>
      {(title || actions) && (
        <header className="flex items-center justify-between gap-3 border-b border-slate-100 px-4 py-3">
          <h3 className="text-sm font-semibold text-slate-900">{title}</h3>
          <div className="flex items-center gap-2">{actions}</div>
        </header>
      )}
      <div className={pad ? 'p-4' : ''}>{children}</div>
    </section>
  )
}

export function PageHeader({ title, subtitle, actions }: { title: string; subtitle?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
      <div>
        <h1 className="text-xl font-semibold tracking-tight text-slate-900">{title}</h1>
        {subtitle && <p className="mt-1 text-sm text-slate-500">{subtitle}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  )
}

export function Stat({ label, value, hint, tone, icon }: { label: string; value: ReactNode; hint?: ReactNode; tone?: string; icon?: ReactNode }) {
  const accent = { green: 'text-emerald-600', amber: 'text-amber-600', red: 'text-rose-600', indigo: 'text-indigo-600', gray: 'text-slate-500' }[tone ?? 'gray']
  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
      <div className="flex items-center justify-between">
        <p className="text-xs font-medium uppercase tracking-wide text-slate-500">{label}</p>
        {icon && <span className={accent}>{icon}</span>}
      </div>
      <p className="num mt-2 text-2xl font-semibold text-slate-900">{value}</p>
      {hint && <p className="mt-1 text-xs text-slate-500">{hint}</p>}
    </div>
  )
}

type BtnProps = ButtonHTMLAttributes<HTMLButtonElement> & { variant?: 'primary' | 'secondary' | 'ghost' | 'danger' | 'success'; size?: 'sm' | 'md'; loading?: boolean }
export function Button({ variant = 'secondary', size = 'md', loading, className, children, disabled, ...rest }: BtnProps) {
  const v = {
    primary: 'bg-indigo-600 text-white hover:bg-indigo-500 shadow-sm',
    secondary: 'bg-white text-slate-700 ring-1 ring-inset ring-slate-300 hover:bg-slate-50 shadow-sm',
    ghost: 'text-slate-600 hover:bg-slate-100',
    danger: 'bg-rose-600 text-white hover:bg-rose-500 shadow-sm',
    success: 'bg-emerald-600 text-white hover:bg-emerald-500 shadow-sm',
  }[variant]
  return (
    <button {...rest} disabled={disabled || loading}
      className={cx('inline-flex items-center justify-center gap-1.5 rounded-lg font-medium transition disabled:cursor-not-allowed disabled:opacity-50',
        size === 'sm' ? 'px-2.5 py-1.5 text-xs' : 'px-3.5 py-2 text-sm', v, className)}>
      {loading && <Loader2 size={14} className="animate-spin" />}
      {children}
    </button>
  )
}

export function Spinner({ label = 'Loading…' }: { label?: string }) {
  return (
    <div className="flex items-center justify-center gap-2 py-16 text-sm text-slate-500">
      <Loader2 className="animate-spin" size={18} /> {label}
    </div>
  )
}

export function Empty({ title, hint, icon }: { title: string; hint?: ReactNode; icon?: ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center py-14 text-center">
      <div className="mb-3 rounded-full bg-slate-100 p-3 text-slate-400">{icon ?? <Inbox size={22} />}</div>
      <p className="text-sm font-medium text-slate-700">{title}</p>
      {hint && <p className="mt-1 max-w-md text-sm text-slate-500">{hint}</p>}
    </div>
  )
}

export function ErrorBox({ error }: { error: unknown }) {
  if (!error) return null
  return <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-700">{(error as Error).message ?? String(error)}</div>
}

export function Table({ head, children }: { head: ReactNode[]; children: ReactNode }) {
  return (
    <div className="overflow-x-auto">
      <table className="min-w-full text-sm">
        <thead>
          <tr className="border-b border-slate-200 bg-slate-50/60 text-left text-xs font-medium uppercase tracking-wide text-slate-500">
            {head.map((h, i) => <th key={i} className="whitespace-nowrap px-4 py-2.5">{h}</th>)}
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-100">{children}</tbody>
      </table>
    </div>
  )
}

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label className="block">
      <span className="mb-1 block text-xs font-medium text-slate-600">{label}</span>
      {children}
    </label>
  )
}
export const inputCls = 'block w-full rounded-lg border-0 px-3 py-2 text-sm text-slate-900 ring-1 ring-inset ring-slate-300 placeholder:text-slate-400 focus:ring-2 focus:ring-indigo-500 bg-white'

// ------------------------------------------------------------------ data hook
export function useFetch<T>(fn: () => Promise<T>, deps: unknown[] = [], pollMs?: number) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [loading, setLoading] = useState(true)
  const [tick, setTick] = useState(0)
  useEffect(() => {
    let alive = true
    const run = () => fn().then((d) => { if (alive) { setData(d); setError(null) } }).catch((e) => alive && setError(e)).finally(() => alive && setLoading(false))
    run()
    const id = pollMs ? window.setInterval(run, pollMs) : undefined
    return () => { alive = false; if (id) window.clearInterval(id) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick])
  return { data, error, loading, reload: () => setTick((t) => t + 1), setData }
}

export function Modal({ open, onClose, title, children, wide }: { open: boolean; onClose: () => void; title: string; children: ReactNode; wide?: boolean }) {
  useEffect(() => {
    const h = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [onClose])
  if (!open) return null
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4" onClick={onClose} role="dialog" aria-modal="true" aria-label={title}>
      <div className={cx('max-h-[90vh] w-full overflow-auto rounded-xl bg-white shadow-xl slide-in', wide ? 'max-w-3xl' : 'max-w-lg')} onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center justify-between border-b border-slate-100 px-5 py-3">
          <h3 className="text-sm font-semibold">{title}</h3>
          <button onClick={onClose} className="rounded p-1 text-slate-400 hover:bg-slate-100" aria-label="Close">✕</button>
        </div>
        <div className="p-5">{children}</div>
      </div>
    </div>
  )
}
