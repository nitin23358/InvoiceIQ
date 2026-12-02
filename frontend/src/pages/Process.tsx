import { useCallback, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { FileUp, Mail, UploadCloud, XCircle } from 'lucide-react'
import { api, type InvoiceRow, type Run } from '../api'
import { LiveRun } from '../components/LiveRun'
import { Badge, Card, DecisionBadge, PageHeader, ago, cx, fmtMoney, useFetch } from '../components/ui'
import { useAuth } from '../auth'

type UploadResult = { filename: string; accepted: boolean; invoice_id?: number; run_id?: number; error?: string; error_code?: string }
type RunRow = Run & { invoice: InvoiceRow }

export default function Process() {
  const { can } = useAuth()
  const [drag, setDrag] = useState(false)
  const [busy, setBusy] = useState(false)
  const [rejected, setRejected] = useState<UploadResult[]>([])
  const [selected, setSelected] = useState<number | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)
  const runs = useFetch(() => api.get<RunRow[]>('/api/runs?limit=25'), [], 2500)

  const submit = useCallback(async (files: File[]) => {
    if (!files.length) return
    setBusy(true)
    const emls = files.filter((f) => f.name.toLowerCase().endsWith('.eml'))
    const docs = files.filter((f) => !f.name.toLowerCase().endsWith('.eml'))
    const bad: UploadResult[] = []
    let first: number | null = null
    try {
      if (docs.length) {
        const fd = new FormData()
        docs.forEach((f) => fd.append('files', f))
        const r = await api.upload<{ results: UploadResult[] }>('/api/invoices/upload', fd)
        r.results.forEach((x) => { if (!x.accepted) bad.push(x); else if (first === null) first = x.run_id! })
      }
      if (emls.length) {
        const fd = new FormData()
        emls.forEach((f) => fd.append('files', f))
        const r = await api.upload<{ filename: string; status: string; invoices: { run_id: number }[] }[]>('/api/emails/ingest-eml', fd)
        r.forEach((e) => {
          if (e.invoices.length && first === null) first = e.invoices[0].run_id
          if (!e.invoices.length) bad.push({ filename: e.filename, accepted: false, error: `Email ${e.status.replace(/_/g, ' ').toLowerCase()}` })
        })
      }
    } catch (e) {
      bad.push({ filename: files.map((f) => f.name).join(', '), accepted: false, error: (e as Error).message })
    }
    setRejected(bad)
    if (first !== null) setSelected(first)
    runs.reload()
    setBusy(false)
  }, [runs])

  const list = runs.data ?? []
  const current = selected ?? list[0]?.id ?? null
  const currentRow = list.find((r) => r.id === current)

  return (
    <div>
      <PageHeader title="Process invoices" subtitle="Upload invoices or vendor emails. Each file runs through the real workflow; stages stream live from the backend." />
      <div className="grid gap-4 lg:grid-cols-5">
        <div className="space-y-4 lg:col-span-2">
          {can('upload') ? (
            <div onDragOver={(e) => { e.preventDefault(); setDrag(true) }} onDragLeave={() => setDrag(false)}
              onDrop={(e) => { e.preventDefault(); setDrag(false); submit(Array.from(e.dataTransfer.files)) }}
              onClick={() => fileRef.current?.click()} role="button" tabIndex={0} onKeyDown={(e) => e.key === 'Enter' && fileRef.current?.click()}
              className={cx('flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed px-6 py-10 text-center transition',
                drag ? 'border-indigo-500 bg-indigo-50' : 'border-slate-300 bg-white hover:border-indigo-400 hover:bg-slate-50')}>
              <UploadCloud size={30} className={drag ? 'text-indigo-600' : 'text-slate-400'} />
              <p className="mt-3 text-sm font-medium text-slate-800">{busy ? 'Uploading…' : 'Drop invoices here or click to browse'}</p>
              <p className="mt-1 text-xs text-slate-500">PDF (native, scanned or mixed), PNG, JPEG · multiple files · .eml vendor emails · max 15 MB</p>
              <input ref={fileRef} type="file" multiple hidden accept=".pdf,.png,.jpg,.jpeg,.eml,application/pdf,image/png,image/jpeg,message/rfc822"
                onChange={(e) => { submit(Array.from(e.target.files ?? [])); e.target.value = '' }} />
            </div>
          ) : <Card><p className="text-sm text-slate-500">Your role is read-only.</p></Card>}
          {rejected.length > 0 && (
            <div className="space-y-2">
              {rejected.map((r, i) => (
                <div key={i} className="flex items-start gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-800 slide-in">
                  <XCircle size={16} className="mt-0.5 shrink-0" /><div><p className="font-medium">{r.filename}</p><p className="text-xs">{r.error}</p></div>
                </div>
              ))}
            </div>
          )}
          <Card title="Recent runs" pad={false} actions={<span className="text-[11px] text-slate-400">auto-refreshing</span>}>
            <ul className="max-h-[520px] divide-y divide-slate-100 overflow-y-auto">
              {list.length === 0 && <li className="px-4 py-6 text-center text-sm text-slate-500">No runs yet.</li>}
              {list.map((r) => (
                <li key={r.id}>
                  <button onClick={() => setSelected(r.id)} className={cx('flex w-full items-center gap-3 px-4 py-2.5 text-left hover:bg-slate-50', current === r.id && 'bg-indigo-50/60')}>
                    {r.invoice.source === 'EMAIL' ? <Mail size={15} className="text-violet-500" /> : <FileUp size={15} className="text-sky-500" />}
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-sm font-medium text-slate-800">{r.invoice.filename}</p>
                      <p className="truncate text-[11px] text-slate-500">Run #{r.id} · {r.trigger.toLowerCase()} · {r.status === 'RUNNING' ? r.current_stage?.replace(/_/g, ' ').toLowerCase() : ago(r.created_at)}</p>
                    </div>
                    <DecisionBadge inv={r.status === 'RUNNING' || r.status === 'QUEUED' ? { processing_status: r.status === 'RUNNING' ? 'PROCESSING' : 'QUEUED' } : r.invoice} />
                  </button>
                </li>
              ))}
            </ul>
          </Card>
        </div>
        <div className="lg:col-span-3">
          <Card title={currentRow ? <span className="flex items-center gap-2">Live run — {currentRow.invoice.filename}<Badge tone="gray">{currentRow.invoice.ref}</Badge></span> : 'Live run'}
            actions={currentRow && <Link className="text-xs font-medium text-indigo-600" to={`/invoices/${currentRow.invoice_id}`}>Open invoice →</Link>}>
            {current ? (
              <>
                <LiveRun key={current} runId={current} onFinished={() => runs.reload()} />
                {currentRow && currentRow.status === 'COMPLETED' && currentRow.invoice.decision_summary && (
                  <div className={cx('mt-4 rounded-lg border p-3 text-sm slide-in',
                    currentRow.invoice.effective_decision === 'APPROVED' ? 'border-emerald-200 bg-emerald-50 text-emerald-900' :
                      currentRow.invoice.effective_decision === 'REJECTED' ? 'border-rose-200 bg-rose-50 text-rose-900' : 'border-amber-200 bg-amber-50 text-amber-900')}>
                    <div className="mb-1 flex items-center justify-between gap-2"><DecisionBadge inv={currentRow.invoice} />
                      <span className="num text-xs">{fmtMoney(currentRow.invoice.total_amount, currentRow.invoice.currency)}</span></div>
                    {currentRow.invoice.decision_summary}
                  </div>
                )}
              </>
            ) : <p className="py-10 text-center text-sm text-slate-500">Upload a file to watch it being processed.</p>}
          </Card>
        </div>
      </div>
    </div>
  )
}
