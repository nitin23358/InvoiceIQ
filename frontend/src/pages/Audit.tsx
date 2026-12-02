import { Fragment, useState } from 'react'
import { Link } from 'react-router-dom'
import { ChevronLeft, ChevronRight, Search } from 'lucide-react'
import { api } from '../api'
import { Badge, Button, Card, Empty, PageHeader, Spinner, Table, cx, fmtDateTime, inputCls, titleCase, useFetch } from '../components/ui'

type Row = { id: number; at: string; actor: string; action: string; entity_type: string; entity_id: string | null; summary: string | null
  before: Record<string, unknown> | null; after: Record<string, unknown> | null; reason: string | null; correlation_id: string | null }

const actionTone = (a: string) => a.includes('APPROVED') ? 'green' : a.includes('REJECT') || a.includes('INVALID') || a.includes('FAILED') ? 'red'
  : a.includes('EXCEPTION') || a.includes('REVIEW') || a.includes('CORRECT') ? 'amber' : a.includes('EMAIL') ? 'violet' : 'gray'

export default function Audit() {
  const [q, setQ] = useState('')
  const [search, setSearch] = useState('')
  const [action, setAction] = useState('')
  const [page, setPage] = useState(1)
  const [open, setOpen] = useState<number | null>(null)
  const qs = new URLSearchParams({ page: String(page), page_size: '50', ...(search && { search }), ...(action && { action }) })
  const { data, loading } = useFetch(() => api.get<{ items: Row[]; total: number; actions: string[] }>(`/api/audit?${qs}`), [qs.toString()], 8000)
  const pages = data ? Math.max(1, Math.ceil(data.total / 50)) : 1
  return (
    <div>
      <PageHeader title="Audit trail" subtitle="Append-only record of system decisions and every human action (who, what, when, why, before/after)." />
      <Card pad={false}>
        <div className="flex flex-wrap gap-3 border-b border-slate-100 p-3">
          <form className="relative min-w-[260px] flex-1" onSubmit={(e) => { e.preventDefault(); setSearch(q); setPage(1) }}>
            <Search size={15} className="absolute left-3 top-2.5 text-slate-400" />
            <input className={cx(inputCls, 'pl-9')} placeholder="Search summary, actor, reason or correlation id" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search audit" />
          </form>
          <select className={cx(inputCls, 'w-auto')} value={action} onChange={(e) => { setAction(e.target.value); setPage(1) }} aria-label="Action">
            <option value="">All actions</option>{data?.actions.map((a) => <option key={a} value={a}>{titleCase(a)}</option>)}
          </select>
        </div>
        {loading && !data ? <Spinner /> : !data?.items.length ? <Empty title="No audit entries" /> : (
          <Table head={['When', 'Actor', 'Action', 'Entity', 'Summary']}>
            {data.items.map((a) => (
              <Fragment key={a.id}>
                <tr className="cursor-pointer align-top hover:bg-slate-50" onClick={() => setOpen(open === a.id ? null : a.id)}>
                  <td className="whitespace-nowrap px-4 py-2 text-xs text-slate-500">{fmtDateTime(a.at)}</td>
                  <td className="px-4 py-2 text-xs">{a.actor}</td>
                  <td className="px-4 py-2"><Badge tone={actionTone(a.action)}>{titleCase(a.action)}</Badge></td>
                  <td className="whitespace-nowrap px-4 py-2 text-xs">{a.entity_type === 'invoice' && a.entity_id ? <Link className="text-indigo-600" to={`/invoices/${a.entity_id}`} onClick={(e) => e.stopPropagation()}>invoice #{a.entity_id}</Link> : `${a.entity_type}${a.entity_id ? ` #${a.entity_id}` : ''}`}</td>
                  <td className="max-w-2xl px-4 py-2 text-xs text-slate-700">{a.summary}{a.reason && <span className="text-slate-500"> — reason: {a.reason}</span>}</td>
                </tr>
                {open === a.id && (a.before || a.after || a.correlation_id) && (
                  <tr key={`${a.id}-d`}><td colSpan={5} className="bg-slate-50 px-4 py-2">
                    <div className="grid gap-2 text-[11px] md:grid-cols-2">
                      <pre className="overflow-auto whitespace-pre-wrap rounded bg-white p-2">before: {JSON.stringify(a.before, null, 2)}</pre>
                      <pre className="overflow-auto whitespace-pre-wrap rounded bg-white p-2">after: {JSON.stringify(a.after, null, 2)}</pre>
                    </div>
                    {a.correlation_id && <p className="mt-1 font-mono text-[11px] text-slate-500">correlation {a.correlation_id}</p>}
                  </td></tr>
                )}
              </Fragment>
            ))}
          </Table>
        )}
        <div className="flex items-center justify-between border-t border-slate-100 px-4 py-2.5 text-xs text-slate-500">
          <span>{data?.total ?? 0} entries · page {page}/{pages}</span>
          <div className="flex gap-1"><Button size="sm" disabled={page <= 1} onClick={() => setPage(page - 1)}><ChevronLeft size={14} /></Button><Button size="sm" disabled={page >= pages} onClick={() => setPage(page + 1)}><ChevronRight size={14} /></Button></div>
        </div>
      </Card>
    </div>
  )
}
