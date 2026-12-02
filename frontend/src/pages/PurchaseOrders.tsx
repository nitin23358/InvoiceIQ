import { useRef, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { ArrowLeft, Download, Search, Upload } from 'lucide-react'
import { api, withToken, type InvoiceRow } from '../api'
import { useAuth } from '../auth'
import { Badge, Button, Card, DecisionBadge, ErrorBox, PageHeader, Spinner, Stat, Table, cx, fmtDate, fmtDateTime, fmtMoney, inputCls, useFetch } from '../components/ui'

type PO = { id: number; po_number: string; vendor_id: number; vendor_name: string; currency: string; status: string; description: string
  issue_date: string; expiry_date: string | null; total_amount: string; committed_amount: string; remaining_amount: string; utilisation_pct: number; invoice_count?: number }

function Util({ pct }: { pct: number }) {
  return (
    <div className="flex items-center gap-2">
      <div className="h-1.5 w-24 rounded-full bg-slate-100"><div className={cx('h-1.5 rounded-full', pct >= 100 ? 'bg-rose-500' : pct > 80 ? 'bg-amber-500' : 'bg-emerald-500')} style={{ width: `${Math.min(100, pct)}%` }} /></div>
      <span className="num text-[11px] text-slate-500">{pct}%</span>
    </div>
  )
}
const statusTone = (s: string) => (s === 'OPEN' ? 'green' : s === 'CLOSED' ? 'gray' : 'red')

export function POList() {
  const nav = useNavigate()
  const { can } = useAuth()
  const [q, setQ] = useState('')
  const { data, loading, reload } = useFetch(() => api.get<PO[]>(`/api/pos${q ? `?search=${encodeURIComponent(q)}` : ''}`), [q])
  const fileRef = useRef<HTMLInputElement>(null)
  const [res, setRes] = useState<{ imported: number; errors: string[] } | null>(null)
  const [err, setErr] = useState<unknown>(null)
  const importCsv = async (f?: File) => {
    if (!f) return
    const fd = new FormData()
    fd.append('file', f)
    setErr(null)
    try { setRes(await api.upload('/api/pos/import', fd)); reload() } catch (e) { setErr(e) }
  }
  return (
    <div>
      <PageHeader title="Purchase orders" subtitle="Authorised amounts, amounts committed by approved invoices and remaining balance (two-way match: invoice ↔ PO)."
        actions={<>
          <a href={withToken('/api/pos/template.csv')}><Button><Download size={14} /> CSV template</Button></a>
          {can('manage_master_data') && <Button variant="primary" onClick={() => fileRef.current?.click()}><Upload size={14} /> Import CSV</Button>}
          <input ref={fileRef} type="file" accept=".csv,text/csv" hidden onChange={(e) => { importCsv(e.target.files?.[0]); e.target.value = '' }} />
        </>} />
      <ErrorBox error={err} />
      {res && <div className={cx('mb-3 rounded-lg px-3 py-2 text-sm', res.errors.length ? 'bg-rose-50 text-rose-800' : 'bg-emerald-50 text-emerald-800')}>
        {res.errors.length ? <>Import rejected (nothing written): {res.errors.slice(0, 5).join('; ')}</> : <>Imported {res.imported} PO(s).</>}</div>}
      <Card pad={false}>
        <div className="border-b border-slate-100 p-3"><div className="relative max-w-sm"><Search size={15} className="absolute left-3 top-2.5 text-slate-400" />
          <input className={cx(inputCls, 'pl-9')} placeholder="Search PO, vendor, description" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search POs" /></div></div>
        {loading && !data ? <Spinner /> : (
          <Table head={['PO', 'Vendor', 'Status', 'Validity', 'Authorised', 'Committed', 'Remaining', 'Utilisation', 'Invoices']}>
            {data?.map((p) => (
              <tr key={p.id} className="cursor-pointer hover:bg-slate-50" onClick={() => nav(`/pos/${p.id}`)}>
                <td className="px-4 py-2.5"><p className="font-mono text-xs font-medium">{p.po_number}</p><p className="text-[11px] text-slate-500">{p.description}</p></td>
                <td className="px-4 py-2.5 text-slate-700">{p.vendor_name}</td>
                <td className="px-4 py-2.5"><Badge tone={statusTone(p.status)}>{p.status}</Badge></td>
                <td className="whitespace-nowrap px-4 py-2.5 text-xs text-slate-500">{fmtDate(p.issue_date)} – {fmtDate(p.expiry_date)}</td>
                <td className="num px-4 py-2.5 text-right">{fmtMoney(p.total_amount, p.currency)}</td>
                <td className="num px-4 py-2.5 text-right text-slate-600">{fmtMoney(p.committed_amount, p.currency)}</td>
                <td className="num px-4 py-2.5 text-right font-medium">{fmtMoney(p.remaining_amount, p.currency)}</td>
                <td className="px-4 py-2.5"><Util pct={p.utilisation_pct} /></td>
                <td className="num px-4 py-2.5 text-center">{p.invoice_count}</td>
              </tr>
            ))}
          </Table>
        )}
      </Card>
    </div>
  )
}

type PODetailT = PO & { lines: { id: number; line_no: number; item_code: string; description: string; quantity: string; unit_price: string; tax_rate: string; invoiced_quantity: string }[]
  invoices: InvoiceRow[]; commitments: { id: number; invoice_id: number; amount: string; status: string; created_by: string; created_at: string }[]; pending_review_amount: string }

export function PODetail() {
  const { id } = useParams()
  const { data: po, loading, error } = useFetch(() => api.get<PODetailT>(`/api/pos/${id}`), [id])
  if (loading) return <Spinner />
  if (error || !po) return <ErrorBox error={error} />
  return (
    <div>
      <Link to="/pos" className="mb-3 inline-flex items-center gap-1 text-xs font-medium text-slate-500"><ArrowLeft size={13} /> Purchase orders</Link>
      <PageHeader title={po.po_number} subtitle={<>{po.description} · <Link className="text-indigo-600" to={`/vendors/${po.vendor_id}`}>{po.vendor_name}</Link> · valid {fmtDate(po.issue_date)} – {fmtDate(po.expiry_date)}</>}
        actions={<Badge tone={statusTone(po.status)}>{po.status}</Badge>} />
      <div className="mb-4 grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="Authorised" value={fmtMoney(po.total_amount, po.currency)} />
        <Stat label="Committed (approved)" value={fmtMoney(po.committed_amount, po.currency)} hint={<Util pct={po.utilisation_pct} />} />
        <Stat label="Remaining" value={fmtMoney(po.remaining_amount, po.currency)} tone="green" />
        <Stat label="Pending in review" value={fmtMoney(po.pending_review_amount, po.currency)} tone="amber" hint="not yet committed" />
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Lines" pad={false}>
          <Table head={['#', 'Item', 'Qty', 'Invoiced', 'Unit price', 'Tax']}>
            {po.lines.map((l) => (
              <tr key={l.id}><td className="px-4 py-2 text-xs text-slate-400">{l.line_no}</td>
                <td className="px-4 py-2"><p>{l.description}</p><p className="font-mono text-[11px] text-slate-400">{l.item_code}</p></td>
                <td className="num px-4 py-2 text-right">{Number(l.quantity)}</td><td className="num px-4 py-2 text-right">{Number(l.invoiced_quantity)}</td>
                <td className="num px-4 py-2 text-right">{fmtMoney(l.unit_price, po.currency)}</td><td className="num px-4 py-2 text-right">{Number(l.tax_rate)}%</td></tr>
            ))}
          </Table>
        </Card>
        <div className="space-y-4">
          <Card title="Invoices against this PO" pad={false}>
            {po.invoices.length === 0 ? <p className="p-4 text-sm text-slate-500">None yet.</p> : (
              <Table head={['Invoice', 'Amount', 'Decision']}>
                {po.invoices.map((i) => (
                  <tr key={i.id}><td className="px-4 py-2"><Link className="font-medium text-indigo-600" to={`/invoices/${i.id}`}>{i.invoice_number ?? i.ref}</Link><p className="text-[11px] text-slate-400">{fmtDate(i.invoice_date)} · {i.source}</p></td>
                    <td className="num px-4 py-2 text-right">{fmtMoney(i.total_amount, i.currency)}</td><td className="px-4 py-2"><DecisionBadge inv={i} /></td></tr>
                ))}
              </Table>
            )}
          </Card>
          <Card title="Commitment ledger" pad={false}>
            {po.commitments.length === 0 ? <p className="p-4 text-sm text-slate-500">No commitments.</p> : (
              <Table head={['Invoice', 'Amount', 'Status', 'By']}>
                {po.commitments.map((c) => (
                  <tr key={c.id}><td className="px-4 py-2"><Link className="text-indigo-600" to={`/invoices/${c.invoice_id}`}>IQ-{String(c.invoice_id).padStart(6, '0')}</Link></td>
                    <td className="num px-4 py-2 text-right">{fmtMoney(c.amount, po.currency)}</td><td className="px-4 py-2"><Badge tone={c.status === 'ACTIVE' ? 'green' : 'gray'}>{c.status}</Badge></td>
                    <td className="px-4 py-2 text-[11px] text-slate-500">{c.created_by}<br />{fmtDateTime(c.created_at)}</td></tr>
                ))}
              </Table>
            )}
          </Card>
        </div>
      </div>
    </div>
  )
}
