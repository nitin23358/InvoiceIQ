import { useState } from 'react'
import { Link } from 'react-router-dom'
import { Mail, Play, RotateCcw, Upload } from 'lucide-react'
import { api } from '../api'
import { useAuth } from '../auth'
import { LiveRun } from '../components/LiveRun'
import { Badge, Button, Card, ErrorBox, PageHeader, Spinner, Table, cx, titleCase, useFetch } from '../components/ui'

type Doc = { seq: number; id: string; file: string; title: string; channel: string; email: string | null; showcase: string | null; demo: boolean
  holdout: boolean; scanned: boolean; expected: string; expected_rules: string[] }
type Scen = { documents: Doc[]; emails: { id: string; file: string; expect: string; documents: string[] }[] }

const SCRIPT: { step: string; ids: string[]; say: string }[] = [
  { step: '1 · Happy path', ids: ['01_happy_sharma_office'], say: 'Clean GST invoice → every check passes → approved, PO balance committed.' },
  { step: '2 · Duplicate across channels', ids: ['E1', '03_technova_amc_duplicate_upload'], say: 'Original arrives by email and is approved; the same invoice re-sent as a different PDF via upload is rejected as a business duplicate.' },
  { step: '3 · Cumulative PO overrun', ids: ['04_precision_cnc_partial_1', '05_precision_cnc_partial_2_exceeds'], say: 'Two partial invoices each look fine; together they exceed the PO authorisation → review with the exact excess.' },
  { step: '4 · Missing / ambiguous PO', ids: ['06_bluewave_no_po_ambiguous'], say: 'No PO quoted; two freight POs fit → ranked candidates with evidence, never auto-approved.' },
  { step: '5 · Low-quality scan', ids: ['07_metro_scanned_inconsistent'], say: 'Skewed noisy scan → OCR → printed total ≠ subtotal + tax → review, discrepancy highlighted on the page.' },
]

export default function Demo() {
  const { can } = useAuth()
  const { data, loading, error } = useFetch(() => api.get<Scen>('/api/demo/scenarios'), [])
  const [runId, setRunId] = useState<number | null>(null)
  const [last, setLast] = useState<{ id: string; invoice_id?: number; msg?: string } | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [err, setErr] = useState<unknown>(null)
  const run = async (id: string, channel?: string) => {
    setBusy(id); setErr(null)
    try {
      const r = await api.post<any>('/api/demo/run', { id, channel }) // eslint-disable-line @typescript-eslint/no-explicit-any
      if (r.kind === 'email') {
        const first = r.invoices?.[0]
        setRunId(first?.run_id ?? null)
        setLast({ id, invoice_id: first?.invoice_id, msg: `Email ${titleCase(r.status)} — ${r.invoices?.length ?? 0} invoice(s) queued` })
      } else if (r.accepted) { setRunId(r.run_id); setLast({ id, invoice_id: r.invoice_id }) }
      else setLast({ id, msg: `Upload rejected: ${r.error}` })
    } catch (e) { setErr(e) } finally { setBusy(null) }
  }
  const reset = async () => {
    if (!window.confirm('Delete all invoices, runs, emails and audit entries and restore seed procurement data?')) return
    setErr(null)
    try { await api.post('/api/demo/reset'); setRunId(null); setLast({ id: 'reset', msg: 'Demo data reset to seed state.' }) } catch (e) { setErr(e) }
  }
  if (loading) return <Spinner />
  if (error) return <ErrorBox error={error} />
  const docs = data!.documents
  const name = (id: string) => docs.find((d) => d.id === id)?.title ?? data!.emails.find((e) => e.id === id)?.expect ?? id
  return (
    <div>
      <PageHeader title="Demo center" subtitle="Each button submits a real test file through the real ingestion path (upload or .eml). Nothing is pre-computed — watch it run live."
        actions={can('demo_admin') && <Button variant="danger" onClick={reset}><RotateCcw size={14} /> Reset demo data</Button>} />
      <ErrorBox error={err} />
      <div className="grid gap-4 xl:grid-cols-5">
        <div className="space-y-4 xl:col-span-2">
          <Card title="Guided scenarios — run in order">
            <ol className="space-y-3">
              {SCRIPT.map((s) => (
                <li key={s.step} className="rounded-lg border border-slate-200 p-3">
                  <p className="text-sm font-semibold text-slate-900">{s.step}</p>
                  <p className="mt-0.5 text-xs text-slate-600">{s.say}</p>
                  <div className="mt-2 flex flex-wrap gap-2">
                    {s.ids.map((id) => (
                      <Button key={id} size="sm" variant={last?.id === id ? 'primary' : 'secondary'} loading={busy === id} onClick={() => run(id)} disabled={!can('upload')}>
                        {id.startsWith('E') ? <Mail size={12} /> : <Upload size={12} />} {id.startsWith('E') ? `Email ${id}` : name(id).split(':')[0].slice(0, 38)}
                      </Button>
                    ))}
                  </div>
                </li>
              ))}
            </ol>
          </Card>
          <Card title="Email fixtures">
            <ul className="space-y-2 text-sm">
              {data!.emails.map((e) => (
                <li key={e.id} className="flex items-center justify-between gap-2"><span><b>{e.id}</b> <span className="text-xs text-slate-500">{e.expect}</span></span>
                  <Button size="sm" loading={busy === e.id} onClick={() => run(e.id)}><Mail size={12} /> Deliver</Button></li>
              ))}
            </ul>
          </Card>
        </div>
        <div className="xl:col-span-3">
          <Card title="Live run" actions={last?.invoice_id && <Link className="text-xs font-medium text-indigo-600" to={`/invoices/${last.invoice_id}`}>Open invoice & explanation →</Link>}>
            {last?.msg && <p className="mb-3 rounded bg-slate-50 px-3 py-2 text-sm text-slate-700">{last.msg}</p>}
            {runId ? <LiveRun key={runId} runId={runId} /> : <p className="py-10 text-center text-sm text-slate-500">Pick a scenario to start.</p>}
          </Card>
        </div>
      </div>
      <Card className="mt-4" title={`All ${docs.length} test documents (ground-truth manifest)`} pad={false}>
        <Table head={['#', 'Scenario', 'Channel', 'Expected', 'Expected rules', '']}>
          {docs.map((d) => (
            <tr key={d.id} className={cx(d.showcase && 'bg-indigo-50/30')}>
              <td className="px-4 py-2 text-xs text-slate-400">{d.seq}</td>
              <td className="px-4 py-2"><p className="text-sm text-slate-800">{d.title}</p><p className="font-mono text-[11px] text-slate-400">{d.file}
                {d.holdout && <Badge tone="violet" className="ml-1">hold-out layout</Badge>}{d.scanned && <Badge tone="blue" className="ml-1">scan</Badge>}{d.showcase && <Badge tone="indigo" className="ml-1">showcase</Badge>}</p></td>
              <td className="px-4 py-2 text-xs">{d.channel}{d.email ? ` (${d.email})` : ''}</td>
              <td className="px-4 py-2"><Badge tone={d.expected === 'APPROVED' ? 'green' : d.expected === 'REJECTED' ? 'red' : d.expected.startsWith('REVIEW') ? 'amber' : 'gray'}>{titleCase(d.expected)}</Badge></td>
              <td className="px-4 py-2 font-mono text-[11px] text-slate-500">{d.expected_rules.join(', ')}</td>
              <td className="px-4 py-2 text-right">
                <div className="flex justify-end gap-1">
                  <Button size="sm" loading={busy === d.id} onClick={() => run(d.id, 'upload')} disabled={!can('upload')}><Play size={12} /> Upload</Button>
                  {d.email && <Button size="sm" onClick={() => run(d.id, 'email')}><Mail size={12} /></Button>}
                </div>
              </td>
            </tr>
          ))}
        </Table>
      </Card>
    </div>
  )
}
