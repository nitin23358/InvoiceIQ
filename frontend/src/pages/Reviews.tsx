import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ClipboardCheck } from 'lucide-react'
import { api, type InvoiceRow } from '../api'
import { Badge, Card, DecisionBadge, Empty, PageHeader, Spinner, Table, ago, cx, fmtDateTime, fmtMoney, titleCase, useFetch } from '../components/ui'

type Task = { id: number; invoice_id: number; status: string; priority: number; reasons: { code: string; message: string }[]; created_at: string;
  resolution: string | null; resolution_note: string | null; resolved_by: string | null; resolved_at: string | null; invoice: InvoiceRow }

export default function Reviews() {
  const nav = useNavigate()
  const [status, setStatus] = useState('OPEN')
  const { data, loading } = useFetch(() => api.get<Task[]>(`/api/reviews?status=${status}`), [status], 5000)
  return (
    <div>
      <PageHeader title="Review queue" subtitle="Invoices that could not be decided safely. Highest priority first (fraud signals, duplicates, balance overruns, high value), then oldest." />
      <div className="mb-3 flex rounded-lg bg-slate-100 p-0.5 w-fit">
        {['OPEN', 'RESOLVED'].map((s) => <button key={s} onClick={() => setStatus(s)} className={cx('rounded-md px-3 py-1 text-xs font-medium', status === s ? 'bg-white shadow-sm' : 'text-slate-600')}>{titleCase(s)}</button>)}
      </div>
      <Card pad={false}>
        {loading && !data ? <Spinner /> : !data?.length ? <Empty icon={<ClipboardCheck size={22} />} title={status === 'OPEN' ? 'Queue is clear' : 'Nothing resolved yet'} hint="Invoices needing a human decision appear here automatically." /> : (
          <Table head={['Priority', 'Invoice', 'Vendor', 'Amount', 'Why it needs review', status === 'OPEN' ? 'Waiting' : 'Resolution']}>
            {data.map((t) => (
              <tr key={t.id} className="cursor-pointer align-top hover:bg-slate-50" onClick={() => nav(`/invoices/${t.invoice_id}`)}>
                <td className="px-4 py-3"><Badge tone={t.priority === 1 ? 'red' : 'amber'}>{t.priority === 1 ? 'High' : 'Normal'}</Badge></td>
                <td className="px-4 py-3"><p className="font-medium">{t.invoice.invoice_number ?? <i className="text-slate-400">no number</i>}</p><p className="text-[11px] text-slate-400">{t.invoice.ref} · {t.invoice.source}</p></td>
                <td className="px-4 py-3 text-slate-700">{t.invoice.vendor_name ?? '—'}</td>
                <td className="num px-4 py-3 text-right font-medium">{fmtMoney(t.invoice.total_amount, t.invoice.currency)}</td>
                <td className="max-w-xl px-4 py-3">
                  <div className="mb-1 flex flex-wrap gap-1">{t.reasons.map((r) => <Badge key={r.code} tone="amber">{r.code}</Badge>)}</div>
                  <p className="line-clamp-2 text-xs text-slate-600">{t.reasons[0]?.message}</p>
                </td>
                <td className="whitespace-nowrap px-4 py-3 text-xs text-slate-500">
                  {status === 'OPEN' ? ago(t.created_at) : <><DecisionBadge inv={t.invoice} /><p className="mt-1">{t.resolved_by} · {fmtDateTime(t.resolved_at)}</p></>}
                </td>
              </tr>
            ))}
          </Table>
        )}
      </Card>
    </div>
  )
}
