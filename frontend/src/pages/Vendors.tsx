import { useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { ArrowLeft } from 'lucide-react'
import { api, type InvoiceRow } from '../api'
import { useAuth } from '../auth'
import { Badge, Button, Card, DecisionBadge, ErrorBox, Field, Modal, PageHeader, Spinner, Table, fmtDate, fmtMoney, inputCls, useFetch } from '../components/ui'

type Vendor = { id: number; vendor_code: string; name: string; tax_id: string | null; status: string; email: string | null; address: string | null
  bank_account_masked: string | null; bank_ifsc: string | null; payment_terms_days: number; default_currency: string; aliases: string[]; invoice_count?: number }
const tone = (s: string) => (s === 'APPROVED' ? 'green' : s === 'PENDING' ? 'amber' : 'red')

export function VendorList() {
  const nav = useNavigate()
  const { data, loading } = useFetch(() => api.get<Vendor[]>('/api/vendors'), [])
  return (
    <div>
      <PageHeader title="Vendors" subtitle="Vendor master: identity (tax ID, aliases used for matching), approval status and bank details on file." />
      <Card pad={false}>
        {loading ? <Spinner /> : (
          <Table head={['Code', 'Vendor', 'Tax ID', 'Status', 'Aliases', 'Bank on file', 'Terms', 'Invoices']}>
            {data?.map((v) => (
              <tr key={v.id} className="cursor-pointer hover:bg-slate-50" onClick={() => nav(`/vendors/${v.id}`)}>
                <td className="px-4 py-2.5 font-mono text-xs">{v.vendor_code}</td>
                <td className="px-4 py-2.5 font-medium text-slate-900">{v.name}</td>
                <td className="px-4 py-2.5 font-mono text-xs text-slate-600">{v.tax_id ?? '—'}</td>
                <td className="px-4 py-2.5"><Badge tone={tone(v.status)}>{v.status}</Badge></td>
                <td className="px-4 py-2.5 text-xs text-slate-500">{v.aliases.join(', ')}</td>
                <td className="px-4 py-2.5 font-mono text-xs">{v.bank_account_masked}</td>
                <td className="px-4 py-2.5 text-xs">Net {v.payment_terms_days} · {v.default_currency}</td>
                <td className="num px-4 py-2.5 text-center">{v.invoice_count}</td>
              </tr>
            ))}
          </Table>
        )}
      </Card>
    </div>
  )
}

export function VendorDetail() {
  const { id } = useParams()
  const { can } = useAuth()
  const { data: v, loading, error, reload } = useFetch(() => api.get<Vendor & { invoices: InvoiceRow[]; pos: { id: number; po_number: string; status: string; total_amount: string; remaining_amount: string; currency: string }[] }>(`/api/vendors/${id}`), [id])
  const [open, setOpen] = useState(false)
  const [status, setStatus] = useState('APPROVED')
  const [reason, setReason] = useState('')
  const [err, setErr] = useState<unknown>(null)
  if (loading) return <Spinner />
  if (error || !v) return <ErrorBox error={error} />
  return (
    <div>
      <Link to="/vendors" className="mb-3 inline-flex items-center gap-1 text-xs font-medium text-slate-500"><ArrowLeft size={13} /> Vendors</Link>
      <PageHeader title={v.name} subtitle={`${v.vendor_code} · ${v.tax_id ?? 'no tax ID'} · ${v.address ?? ''}`}
        actions={<><Badge tone={tone(v.status)}>{v.status}</Badge>{can('manage_master_data') && <Button size="sm" onClick={() => { setStatus(v.status); setOpen(true) }}>Change status</Button>}</>} />
      <div className="grid gap-4 lg:grid-cols-3">
        <Card title="Master data">
          <dl className="space-y-2 text-sm">
            {[['Email', v.email], ['Aliases', v.aliases.join(', ')], ['Bank account', v.bank_account_masked], ['IFSC', v.bank_ifsc], ['Payment terms', `Net ${v.payment_terms_days} days`], ['Currency', v.default_currency]].map(([k, val]) => (
              <div key={k} className="flex justify-between gap-3"><dt className="text-slate-500">{k}</dt><dd className="text-right font-medium">{val || '—'}</dd></div>
            ))}
          </dl>
          <p className="mt-3 text-[11px] text-slate-500">Bank details are masked; changes go through the controlled vendor-master process, never from an invoice.</p>
        </Card>
        <Card title="Purchase orders" pad={false} className="lg:col-span-2">
          <Table head={['PO', 'Status', 'Authorised', 'Remaining']}>
            {v.pos.map((p) => <tr key={p.id}><td className="px-4 py-2"><Link className="font-mono text-xs text-indigo-600" to={`/pos/${p.id}`}>{p.po_number}</Link></td><td className="px-4 py-2"><Badge>{p.status}</Badge></td>
              <td className="num px-4 py-2 text-right">{fmtMoney(p.total_amount, p.currency)}</td><td className="num px-4 py-2 text-right">{fmtMoney(p.remaining_amount, p.currency)}</td></tr>)}
          </Table>
        </Card>
        <Card title={`Invoice history (${v.invoices.length})`} pad={false} className="lg:col-span-3">
          <Table head={['Invoice', 'Date', 'Amount', 'PO', 'Decision']}>
            {v.invoices.map((i) => <tr key={i.id}><td className="px-4 py-2"><Link className="font-medium text-indigo-600" to={`/invoices/${i.id}`}>{i.invoice_number ?? i.ref}</Link></td><td className="px-4 py-2 text-xs">{fmtDate(i.invoice_date)}</td>
              <td className="num px-4 py-2 text-right">{fmtMoney(i.total_amount, i.currency)}</td><td className="px-4 py-2 font-mono text-xs">{i.po_number ?? '—'}</td><td className="px-4 py-2"><DecisionBadge inv={i} /></td></tr>)}
          </Table>
        </Card>
      </div>
      <Modal open={open} title="Change vendor status" onClose={() => setOpen(false)}>
        <div className="space-y-3">
          <Field label="Status"><select className={inputCls} value={status} onChange={(e) => setStatus(e.target.value)}><option>APPROVED</option><option>PENDING</option><option>BLOCKED</option></select></Field>
          <Field label="Reason (audited)"><input className={inputCls} value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
          <ErrorBox error={err} />
          <div className="flex justify-end gap-2"><Button onClick={() => setOpen(false)}>Cancel</Button>
            <Button variant="primary" disabled={reason.length < 5} onClick={async () => { try { await api.patch(`/api/vendors/${v.id}/status`, { status, reason }); setOpen(false); reload() } catch (e) { setErr(e) } }}>Save</Button></div>
        </div>
      </Modal>
    </div>
  )
}
