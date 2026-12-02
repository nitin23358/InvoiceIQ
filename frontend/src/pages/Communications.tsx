import { useState } from 'react'
import { Link } from 'react-router-dom'
import { MessageSquare } from 'lucide-react'
import { api } from '../api'
import { useAuth } from '../auth'
import { Badge, Button, Card, Empty, ErrorBox, PageHeader, Spinner, cx, fmtDateTime, inputCls, titleCase, useFetch } from '../components/ui'

type Comm = { id: number; invoice_id: number | null; template: string; to_address: string | null; subject: string; body: string; status: string
  requires_approval: boolean; approved_by: string | null; error: string | null; created_at: string; sent_at: string | null }

export default function Communications() {
  const { can } = useAuth()
  const [status, setStatus] = useState('PENDING_APPROVAL')
  const { data, loading, reload } = useFetch(() => api.get<Comm[]>(`/api/communications${status ? `?status=${status}` : ''}`), [status], 6000)
  const [edit, setEdit] = useState<Record<number, { subject: string; body: string }>>({})
  const [err, setErr] = useState<unknown>(null)
  const act = async (fn: () => Promise<unknown>) => { setErr(null); try { await fn(); reload() } catch (e) { setErr(e) } }
  return (
    <div>
      <PageHeader title="Vendor messages" subtitle="Drafted from recorded rule results (no free-form AI text). Sensitive messages need approval; bank details and internal balances are never included." />
      <div className="mb-3 flex w-fit rounded-lg bg-slate-100 p-0.5">
        {[['PENDING_APPROVAL', 'Awaiting approval'], ['SANDBOXED', 'Sandboxed'], ['SENT', 'Sent'], ['', 'All']].map(([v, l]) => (
          <button key={v} onClick={() => setStatus(v)} className={cx('rounded-md px-3 py-1 text-xs font-medium', status === v ? 'bg-white shadow-sm' : 'text-slate-600')}>{l}</button>
        ))}
      </div>
      <ErrorBox error={err} />
      {loading && !data ? <Spinner /> : !data?.length ? <Card><Empty icon={<MessageSquare size={22} />} title="No messages" /></Card> : (
        <div className="grid gap-3 lg:grid-cols-2">
          {data.map((c) => {
            const e = edit[c.id]
            return (
              <Card key={c.id} title={<span className="flex items-center gap-2">{titleCase(c.template)}<Badge tone={c.status === 'PENDING_APPROVAL' ? 'amber' : c.status === 'BLOCKED' || c.status === 'FAILED' ? 'red' : c.status === 'DISCARDED' ? 'gray' : 'green'}>{titleCase(c.status)}</Badge></span>}
                actions={c.invoice_id && <Link to={`/invoices/${c.invoice_id}`} className="text-xs text-indigo-600">Invoice →</Link>}>
                <p className="mb-2 text-xs text-slate-500">To: {c.to_address ?? <i>no address</i>} · {fmtDateTime(c.created_at)}{c.approved_by && ` · approved by ${c.approved_by}`}</p>
                {e ? (
                  <div className="space-y-2">
                    <input className={inputCls} value={e.subject} onChange={(x) => setEdit({ ...edit, [c.id]: { ...e, subject: x.target.value } })} />
                    <textarea className={inputCls} rows={9} value={e.body} onChange={(x) => setEdit({ ...edit, [c.id]: { ...e, body: x.target.value } })} />
                  </div>
                ) : (<><p className="text-sm font-medium text-slate-900">{c.subject}</p><pre className="mt-1 max-h-56 overflow-auto whitespace-pre-wrap font-sans text-sm text-slate-700">{c.body}</pre></>)}
                {c.error && <p className="mt-2 text-xs text-rose-600">{c.error}</p>}
                {c.status === 'PENDING_APPROVAL' && (
                  <div className="mt-3 flex flex-wrap justify-end gap-2">
                    {e ? <>
                      <Button size="sm" onClick={() => setEdit(({ [c.id]: _, ...rest }) => rest)}>Cancel</Button>
                      <Button size="sm" variant="primary" onClick={() => act(() => api.patch(`/api/communications/${c.id}`, e).then(() => setEdit(({ [c.id]: _, ...rest }) => rest)))}>Save draft</Button>
                    </> : <>
                      {can('review') && <Button size="sm" variant="ghost" onClick={() => act(() => api.post(`/api/communications/${c.id}/discard`))}>Discard</Button>}
                      {can('review') && <Button size="sm" onClick={() => setEdit({ ...edit, [c.id]: { subject: c.subject, body: c.body } })}>Edit</Button>}
                      {can('send_comms') ? <Button size="sm" variant="primary" onClick={() => act(() => api.post(`/api/communications/${c.id}/approve`))}>Approve &amp; send</Button>
                        : <span className="text-xs text-slate-500">AP manager approval required</span>}
                    </>}
                  </div>
                )}
              </Card>
            )
          })}
        </div>
      )}
    </div>
  )
}
