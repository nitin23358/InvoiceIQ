import { Link, useNavigate } from 'react-router-dom'
import { AlertTriangle, CheckCircle2, Clock, Copy, FileText, Timer, Upload, XCircle } from 'lucide-react'
import { api, type InvoiceRow } from '../api'
import { Badge, Button, Card, DecisionBadge, Empty, ErrorBox, PageHeader, Spinner, Stat, Table, ago, fmtMoney, fmtMs, sourceTone, useFetch } from '../components/ui'

type Dash = {
  kpis: Record<string, any> // eslint-disable-line @typescript-eslint/no-explicit-any
  time_saved_estimate: { hours: number; basis: string; assumptions: string }
  decisions_by_day: { date: string; APPROVED: number; REVIEW_REQUIRED: number; REJECTED: number; FAILED: number }[]
  top_failure_reasons: { code: string; name: string; count: number }[]
  sources: Record<string, number>
  vendors: { vendor: string; invoices: number; approved: number; review: number; rejected: number }[]
  recent: InvoiceRow[]
}

const SERIES = [
  { k: 'APPROVED', label: 'Approved', cls: 'bg-emerald-500' },
  { k: 'REVIEW_REQUIRED', label: 'Needs review', cls: 'bg-amber-400' },
  { k: 'REJECTED', label: 'Rejected', cls: 'bg-rose-500' },
  { k: 'FAILED', label: 'Failed', cls: 'bg-slate-400' },
] as const

function money(map: Record<string, string> | undefined) {
  const e = Object.entries(map ?? {})
  if (!e.length) return '—'
  return e.map(([c, v]) => fmtMoney(v, c)).join(' + ')
}

export default function Overview() {
  const nav = useNavigate()
  const { data, error, loading } = useFetch(() => api.get<Dash>('/api/dashboard'), [], 4000)
  if (loading && !data) return <Spinner />
  if (error && !data) return <ErrorBox error={error} />
  if (!data) return null
  const k = data.kpis
  const maxDay = Math.max(1, ...data.decisions_by_day.map((d) => d.APPROVED + d.REVIEW_REQUIRED + d.REJECTED + d.FAILED))
  const maxReason = Math.max(1, ...data.top_failure_reasons.map((r) => r.count))
  return (
    <div>
      <PageHeader title="Overview" subtitle="Live operational view of invoice processing — every number is computed from stored runs."
        actions={<><Link to="/demo"><Button>Demo center</Button></Link><Link to="/process"><Button variant="primary"><Upload size={15} /> Process invoices</Button></Link></>} />
      {k.total_received === 0 ? (
        <Card><Empty title="No invoices processed yet" hint={<>Upload invoices on <Link className="text-indigo-600" to="/process">Process invoices</Link>, ingest an email, or run a scenario from the <Link className="text-indigo-600" to="/demo">Demo center</Link>.</>} /></Card>
      ) : (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4 xl:grid-cols-6">
            <Stat label="Received" value={k.total_received} hint={k.in_flight ? `${k.in_flight} in progress` : `${k.decided} decided`} icon={<FileText size={16} />} />
            <Stat label="Auto-approved" value={k.auto_approved} tone="green" icon={<CheckCircle2 size={16} />} hint={k.auto_approval_rate !== null ? `${k.auto_approval_rate}% straight-through` : undefined} />
            <Stat label="Needs review" value={k.review_required} tone="amber" icon={<AlertTriangle size={16} />} hint={`${k.open_reviews} open in queue`} />
            <Stat label="Rejected" value={k.rejected} tone="red" icon={<XCircle size={16} />} />
            <Stat label="Duplicates caught" value={k.duplicates_detected} tone="indigo" icon={<Copy size={16} />} hint={Object.keys(k.duplicate_value_blocked).length ? `${money(k.duplicate_value_blocked)} blocked` : 'none blocked yet'} />
            <Stat label="Failed / unreadable" value={k.failed} tone="gray" icon={<Clock size={16} />} hint={`${k.failed_invalid_document} invalid doc · ${k.failed_technical} technical`} />
          </div>
          <div className="mt-3 grid gap-3 lg:grid-cols-3">
            <Stat label="Invoice value processed" value={<span className="text-lg">{money(k.value_processed)}</span>} hint={`Approved: ${money(k.value_approved)}`} />
            <Stat label="Avg processing time" value={fmtMs(k.avg_processing_ms)} icon={<Timer size={16} />}
              hint={`Native PDF ${fmtMs(k.avg_processing_ms_native)} · scanned/OCR ${fmtMs(k.avg_processing_ms_ocr)} (measured)`} />
            <div className="rounded-xl border border-dashed border-slate-300 bg-white p-4">
              <div className="flex items-center justify-between">
                <p className="text-xs font-medium uppercase tracking-wide text-slate-500">AP time saved</p>
                <Badge tone="amber">Estimate</Badge>
              </div>
              <p className="num mt-2 text-2xl font-semibold text-slate-900">~{data.time_saved_estimate.hours} h</p>
              <p className="mt-1 text-xs text-slate-500">{data.time_saved_estimate.assumptions}</p>
            </div>
          </div>
          <div className="mt-3 grid gap-3 lg:grid-cols-3">
            <Card className="lg:col-span-2" title="Decisions per day (last 14 days)"
              actions={<div className="flex gap-3">{SERIES.map((s) => <span key={s.k} className="flex items-center gap-1 text-[11px] text-slate-500"><span className={`h-2 w-2 rounded-sm ${s.cls}`} />{s.label}</span>)}</div>}>
              <div className="flex h-44 items-end gap-1.5">
                {data.decisions_by_day.map((d) => {
                  const total = d.APPROVED + d.REVIEW_REQUIRED + d.REJECTED + d.FAILED
                  return (
                    <div key={d.date} className="group flex flex-1 flex-col items-center gap-1" title={`${d.date}: ${total} invoice(s)`}>
                      <div className="flex w-full flex-col-reverse overflow-hidden rounded-t" style={{ height: `${(total / maxDay) * 150}px` }}>
                        {SERIES.map((s) => d[s.k] > 0 && <div key={s.k} className={s.cls} style={{ height: `${(d[s.k] / total) * 100}%` }} />)}
                      </div>
                      <span className="text-[10px] text-slate-400">{d.date.slice(8)}</span>
                    </div>
                  )
                })}
              </div>
            </Card>
            <Card title="Why invoices were stopped" actions={<span className="text-[11px] text-slate-400">failed rule, latest run</span>}>
              {data.top_failure_reasons.length === 0 ? <p className="text-sm text-slate-500">No failed checks.</p> : (
                <ul className="space-y-2">
                  {data.top_failure_reasons.map((r) => (
                    <li key={r.code}>
                      <div className="flex justify-between text-xs"><span className="text-slate-700">{r.name}</span><span className="num font-medium">{r.count}</span></div>
                      <div className="mt-1 h-1.5 rounded-full bg-slate-100"><div className="h-1.5 rounded-full bg-indigo-500" style={{ width: `${(r.count / maxReason) * 100}%` }} /></div>
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          </div>
          <div className="mt-3 grid gap-3 lg:grid-cols-3">
            <Card className="lg:col-span-2" title="Recent activity" pad={false} actions={<Link to="/invoices" className="text-xs font-medium text-indigo-600">View all</Link>}>
              <Table head={['Invoice', 'Vendor', 'Amount', 'Decision', 'Channel', 'Received']}>
                {data.recent.map((i) => (
                  <tr key={i.id} className="cursor-pointer hover:bg-slate-50" onClick={() => nav(`/invoices/${i.id}`)}>
                    <td className="px-4 py-2.5"><p className="font-medium text-slate-900">{i.invoice_number ?? <span className="italic text-slate-400">no number</span>}</p><p className="text-[11px] text-slate-400">{i.ref}</p></td>
                    <td className="px-4 py-2.5 text-slate-700">{i.vendor_name ?? '—'}</td>
                    <td className="num px-4 py-2.5 text-right">{fmtMoney(i.total_amount, i.currency)}</td>
                    <td className="px-4 py-2.5"><DecisionBadge inv={i} /></td>
                    <td className="px-4 py-2.5"><Badge tone={sourceTone(i.source)}>{i.source}</Badge></td>
                    <td className="px-4 py-2.5 text-xs text-slate-500">{ago(i.created_at)}</td>
                  </tr>
                ))}
              </Table>
            </Card>
            <Card title="By vendor" pad={false}>
              <Table head={['Vendor', 'Inv.', '✓', '!', '✕']}>
                {data.vendors.map((v) => (
                  <tr key={v.vendor}>
                    <td className="max-w-[160px] truncate px-4 py-2 text-xs text-slate-700">{v.vendor}</td>
                    <td className="num px-4 py-2 text-xs">{v.invoices}</td>
                    <td className="num px-4 py-2 text-xs text-emerald-700">{v.approved}</td>
                    <td className="num px-4 py-2 text-xs text-amber-700">{v.review}</td>
                    <td className="num px-4 py-2 text-xs text-rose-700">{v.rejected}</td>
                  </tr>
                ))}
              </Table>
              <div className="flex gap-2 border-t border-slate-100 px-4 py-2.5 text-xs text-slate-500">
                Channels: {Object.entries(data.sources).map(([s, n]) => <Badge key={s} tone={sourceTone(s)}>{s} {n}</Badge>)}
              </div>
            </Card>
          </div>
        </>
      )}
    </div>
  )
}
