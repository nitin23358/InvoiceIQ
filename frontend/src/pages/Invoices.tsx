import { useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { ArrowDown, ArrowUp, ChevronLeft, ChevronRight, ScanLine, Search } from 'lucide-react'
import { api, type InvoiceRow } from '../api'
import { Badge, Button, Card, DecisionBadge, Empty, ErrorBox, PageHeader, Spinner, Table, cx, fmtDate, fmtMoney, inputCls, sourceTone, useFetch } from '../components/ui'

const FILTERS = [
  { v: '', label: 'All' }, { v: 'APPROVED', label: 'Approved' }, { v: 'REVIEW_REQUIRED', label: 'Needs review' },
  { v: 'REJECTED', label: 'Rejected' }, { v: 'FAILED', label: 'Failed' },
]

export default function Invoices() {
  const nav = useNavigate()
  const [params, setParams] = useSearchParams()
  const [q, setQ] = useState(params.get('search') ?? '')
  const decision = params.get('decision') ?? ''
  const source = params.get('source') ?? ''
  const page = Number(params.get('page') ?? 1)
  const sort = params.get('sort') ?? 'created_at'
  const order = params.get('order') ?? 'desc'
  const set = (k: string, v: string) => { const p = new URLSearchParams(params); if (v) p.set(k, v); else p.delete(k); if (k !== 'page') p.delete('page'); setParams(p) }
  const qs = new URLSearchParams({ page: String(page), page_size: '20', sort, order, ...(decision && { decision }), ...(source && { source }), ...(params.get('search') && { search: params.get('search')! }) })
  const { data, error, loading } = useFetch(() => api.get<{ items: InvoiceRow[]; total: number }>(`/api/invoices?${qs}`), [qs.toString()], 5000)
  const pages = data ? Math.max(1, Math.ceil(data.total / 20)) : 1
  const sortBy = (k: string) => { const p = new URLSearchParams(params); p.set('sort', k); p.set('order', sort === k && order === 'desc' ? 'asc' : 'desc'); setParams(p) }
  const SortH = ({ k, label }: { k: string; label: string }) => (
    <button onClick={() => sortBy(k)} className="inline-flex items-center gap-1 uppercase">{label}{sort === k && (order === 'desc' ? <ArrowDown size={11} /> : <ArrowUp size={11} />)}</button>
  )
  return (
    <div>
      <PageHeader title="Invoices" subtitle={data ? `${data.total} invoice(s)` : undefined} />
      <Card pad={false}>
        <div className="flex flex-wrap items-center gap-3 border-b border-slate-100 p-3">
          <form onSubmit={(e) => { e.preventDefault(); set('search', q.trim()) }} className="relative min-w-[260px] flex-1">
            <Search size={15} className="absolute left-3 top-2.5 text-slate-400" />
            <input className={cx(inputCls, 'pl-9')} placeholder="Search invoice no., vendor or PO…" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search invoices" />
          </form>
          <div className="flex rounded-lg bg-slate-100 p-0.5">
            {FILTERS.map((f) => (
              <button key={f.v} onClick={() => set('decision', f.v)} className={cx('rounded-md px-2.5 py-1 text-xs font-medium', decision === f.v ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600 hover:text-slate-900')}>{f.label}</button>
            ))}
          </div>
          <select className={cx(inputCls, 'w-auto')} value={source} onChange={(e) => set('source', e.target.value)} aria-label="Channel">
            <option value="">All channels</option><option value="UPLOAD">Upload</option><option value="EMAIL">Email</option><option value="API">API</option>
          </select>
        </div>
        {error ? <div className="p-4"><ErrorBox error={error} /></div> : loading && !data ? <Spinner /> : data && data.items.length === 0 ? <Empty title="No invoices match" hint="Try a different filter or search." /> : (
          <Table head={['Invoice', 'Vendor', <SortH k="invoice_date" label="Inv. date" />, <SortH k="total_amount" label="Amount" />, 'PO', <SortH k="decision" label="Decision" />, 'Channel', <SortH k="created_at" label="Received" />]}>
            {data?.items.map((i) => (
              <tr key={i.id} className="cursor-pointer hover:bg-slate-50" onClick={() => nav(`/invoices/${i.id}`)}>
                <td className="px-4 py-2.5">
                  <p className="font-medium text-slate-900">{i.invoice_number ?? <span className="italic text-slate-400">no number</span>}</p>
                  <p className="flex items-center gap-1 text-[11px] text-slate-400">{i.ref}{i.ocr_used && <span title="Scanned / OCR"><ScanLine size={11} /></span>}{i.doc_type && i.doc_type !== 'invoice' && <Badge>{i.doc_type.replace('_', ' ')}</Badge>}</p>
                </td>
                <td className="px-4 py-2.5"><p className="text-slate-800">{i.vendor_name ?? '—'}</p>{!i.vendor_known && i.vendor_name && <p className="text-[11px] text-amber-700">not in vendor master</p>}</td>
                <td className="px-4 py-2.5 text-slate-600">{fmtDate(i.invoice_date)}</td>
                <td className="num px-4 py-2.5 text-right font-medium">{fmtMoney(i.total_amount, i.currency)}</td>
                <td className="px-4 py-2.5">{i.po_number ? <span className="font-mono text-xs">{i.po_number}</span> : <span className="text-xs text-slate-400">—</span>}{i.po_match_method === 'INFERRED' && <p className="text-[10px] text-amber-700">inferred</p>}</td>
                <td className="max-w-[280px] px-4 py-2.5"><DecisionBadge inv={i} /><p className="mt-0.5 truncate text-[11px] text-slate-500" title={i.decision_summary ?? ''}>{i.decision_summary}</p></td>
                <td className="px-4 py-2.5"><Badge tone={sourceTone(i.source)}>{i.source}</Badge></td>
                <td className="whitespace-nowrap px-4 py-2.5 text-xs text-slate-500">{fmtDate(i.created_at)}</td>
              </tr>
            ))}
          </Table>
        )}
        <div className="flex items-center justify-between border-t border-slate-100 px-4 py-2.5 text-xs text-slate-500">
          <span>Page {page} of {pages}</span>
          <div className="flex gap-1">
            <Button size="sm" disabled={page <= 1} onClick={() => set('page', String(page - 1))}><ChevronLeft size={14} /></Button>
            <Button size="sm" disabled={page >= pages} onClick={() => set('page', String(page + 1))}><ChevronRight size={14} /></Button>
          </div>
        </div>
      </Card>
    </div>
  )
}
