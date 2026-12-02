import { useMemo, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { ArrowLeft, Check, Edit3, Lightbulb, MessageSquarePlus, RefreshCw, ShieldAlert, Undo2, X } from 'lucide-react'
import { api, type InvoiceRow, type RuleRow, type Run } from '../api'
import { useAuth } from '../auth'
import { DocumentViewer, type Highlight } from '../components/DocumentViewer'
import { ChecksList, LiveRun } from '../components/LiveRun'
import {
  Badge, Button, Card, DecisionBadge, ErrorBox, Field, Modal, Spinner, Table, cx, fmtDate, fmtDateTime, fmtMoney, fmtMs,
  inputCls, severityTone, sourceTone, titleCase, useFetch,
} from '../components/ui'

type FieldVal = { value: string | null; raw?: string | null; confidence: string; method: string; note?: string | null; evidence?: { page: number; bbox: number[]; text?: string; ocr_confidence?: number | null; quote?: string } | null }
type Detail = InvoiceRow & Record<string, any> & { // eslint-disable-line @typescript-eslint/no-explicit-any
  rules: RuleRow[]; runs: Run[]; lines: any[]; candidates: any[]; communications: any[]; audit: any[]; notes: any[] // eslint-disable-line @typescript-eslint/no-explicit-any
  extracted: { fields?: Record<string, FieldVal>; lines?: { evidence?: { page: number; bbox: number[] } }[]; quality?: any; classification?: any; text_summary?: any } // eslint-disable-line @typescript-eslint/no-explicit-any
  permissions: { can_review: boolean; can_approve: boolean; can_approve_exception: boolean; hard_blocked: string[]; exception_required: string[]; approval_blocked_reason: string | null }
}

const FIELD_LABELS: [string, string][] = [
  ['vendor_name', 'Vendor name'], ['vendor_tax_id', 'Vendor tax ID (GSTIN)'], ['invoice_number', 'Invoice number'], ['invoice_date', 'Invoice date'],
  ['due_date', 'Due date'], ['po_number', 'PO reference'], ['currency', 'Currency'], ['subtotal', 'Subtotal'], ['discount', 'Discount'],
  ['shipping', 'Shipping'], ['tax_amount', 'Tax'], ['total_amount', 'Total'], ['payment_terms', 'Payment terms'], ['bank_account', 'Bank account'],
  ['bank_ifsc', 'IFSC'],
]
const STAGE_ORDER = ['FIELD_VALIDATION', 'VENDOR_VERIFICATION', 'DUPLICATE_CHECK', 'PO_MATCHING', 'FINANCIAL_VALIDATION']

export default function InvoiceDetail() {
  const { id } = useParams()
  const { can } = useAuth()
  const { data: inv, error, loading, reload } = useFetch(() => api.get<Detail>(`/api/invoices/${id}`), [id],
    undefined)
  const [tab, setTab] = useState<'decision' | 'data' | 'workflow' | 'comms' | 'audit'>('decision')
  const [hover, setHover] = useState<string | null>(null)
  const [modal, setModal] = useState<null | 'approve' | 'reject' | 'fields' | 'note' | 'clarify' | 'reverse' | 'reopen' | { po: any }>(null) // eslint-disable-line @typescript-eslint/no-explicit-any
  const [runId, setRunId] = useState<number | null>(null)
  const [actionErr, setActionErr] = useState<unknown>(null)

  const highlights = useMemo<Highlight[]>(() => {
    if (!inv) return []
    const out: Highlight[] = []
    const failedCodes = new Set(inv.rules.filter((r) => r.outcome === 'FAIL').map((r) => r.code))
    for (const [k, v] of Object.entries(inv.extracted.fields ?? {})) {
      if (v?.evidence?.bbox) {
        const tone = (k === 'total_amount' && (failedCodes.has('ARITH_TOTAL') || failedCodes.has('PO_BALANCE'))) ||
          (k === 'bank_account' && failedCodes.has('VENDOR_BANK_DETAILS')) || (k === 'invoice_number' && [...failedCodes].some((c) => c.startsWith('DUP_'))) ? 'red'
          : v.confidence === 'LOW' || v.method === 'conflict' ? 'amber' : 'indigo'
        out.push({ key: k, page: v.evidence.page, bbox: v.evidence.bbox, label: `${titleCase(k)}: ${v.value ?? ''}`, tone })
      }
    }
    ;(inv.extracted.lines ?? []).forEach((l, i) => l.evidence?.bbox && out.push({ key: `line-${i}`, page: l.evidence.page, bbox: l.evidence.bbox, label: `Line ${i + 1}`, tone: 'green' }))
    return out
  }, [inv])

  if (loading && !inv) return <Spinner />
  if (error) return <ErrorBox error={error} />
  if (!inv) return null

  const processing = inv.processing_status === 'QUEUED' || inv.processing_status === 'PROCESSING'
  const latestRun = runId ?? inv.latest_run_id
  const rotatedPages: number[] = (inv.extracted.text_summary?.pages ?? []).filter((p: any) => p.rotation_corrected).map((p: any) => p.page) // eslint-disable-line @typescript-eslint/no-explicit-any
  // same ordering as the backend explanation: severity, then business priority
  const SEV: Record<string, number> = { BLOCK: 0, REVIEW: 1, WARN: 2, INFO: 3 }
  const PRIO = ['DUP_EXACT_FILE', 'DUP_BUSINESS', 'VENDOR_STATUS', 'DOC_TYPE', 'PO_STATUS', 'VENDOR_BANK_DETAILS', 'PROMPT_INJECTION', 'DUP_NEAR',
    'VENDOR_IDENTIFIED', 'PO_BALANCE', 'PO_REFERENCE', 'PO_VENDOR', 'PO_CURRENCY', 'PO_EXPIRY', 'LINE_PRICE', 'LINE_QTY', 'ITEM_VALUE', 'CORRECTION_CONTROL', 'HIGH_VALUE', 'ARITH_TOTAL', 'ARITH_TAX']
  const rank = (c: string) => (PRIO.includes(c) ? PRIO.indexOf(c) : 99)
  const failed = inv.rules.filter((r) => r.outcome === 'FAIL').sort((a, b) => (SEV[a.severity] ?? 9) - (SEV[b.severity] ?? 9) || rank(a.code) - rank(b.code))
  const isOpen = inv.processing_status === 'DECIDED' && !inv.final_decision && inv.decision !== 'APPROVED'
  const balance = inv.rules.find((r) => r.code === 'PO_BALANCE')?.evidence as Record<string, string> | null | undefined

  const act = async (fn: () => Promise<unknown>, after?: (r: any) => void) => { // eslint-disable-line @typescript-eslint/no-explicit-any
    setActionErr(null)
    try { const r = await fn(); after?.(r); reload() } catch (e) { setActionErr(e) }
  }
  const revalidate = () => act(() => api.post<{ run_id: number }>(`/api/invoices/${inv.id}/revalidate`), (r) => { setRunId(r.run_id); setTab('workflow') })
  const reprocess = () => act(() => api.post<{ run_id: number }>(`/api/invoices/${inv.id}/reprocess`), (r) => { setRunId(r.run_id); setTab('workflow') })

  return (
    <div>
      <Link to="/invoices" className="mb-3 inline-flex items-center gap-1 text-xs font-medium text-slate-500 hover:text-slate-800"><ArrowLeft size={13} /> Invoices</Link>
      {/* ---------- header */}
      <div className="mb-4 flex flex-wrap items-start justify-between gap-4">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-xl font-semibold text-slate-900">{inv.invoice_number ?? <span className="italic text-slate-400">No invoice number</span>}</h1>
            <DecisionBadge inv={inv} size="lg" />
            {inv.doc_type && inv.doc_type !== 'invoice' && <Badge tone="violet">{titleCase(inv.doc_type)}</Badge>}
          </div>
          <p className="mt-1 text-sm text-slate-600">
            {inv.vendor ? <Link className="font-medium text-slate-800 hover:text-indigo-600" to={`/vendors/${inv.vendor.id}`}>{inv.vendor.name}</Link> : (inv.vendor_name_raw ?? 'Unknown vendor')}
            {' · '}<span className="num font-semibold text-slate-900">{fmtMoney(inv.total_amount, inv.currency)}</span>
            {inv.po && <> · <Link className="font-mono text-xs hover:text-indigo-600" to={`/pos/${inv.po.id}`}>{inv.po.po_number}</Link></>}
          </p>
          <p className="mt-1 flex flex-wrap items-center gap-2 text-xs text-slate-500">
            <span>{inv.ref}</span><Badge tone={sourceTone(inv.source)}>{inv.source}</Badge><span>{inv.document.filename}</span>
            <span>· received {fmtDateTime(inv.created_at)}</span>{inv.processing_ms ? <span>· processed in {fmtMs(inv.processing_ms)}</span> : null}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {inv.permissions.can_review && isOpen && <>
            <Button onClick={() => setModal('fields')}><Edit3 size={14} /> Correct data</Button>
            <Button onClick={revalidate}><RefreshCw size={14} /> Re-validate</Button>
            <Button onClick={() => setModal('clarify')}><MessageSquarePlus size={14} /> Ask vendor</Button>
            <Button variant="danger" onClick={() => setModal('reject')}><X size={14} /> Reject</Button>
            <Button variant="success" disabled={!!inv.permissions.approval_blocked_reason} title={inv.permissions.approval_blocked_reason ?? ''} onClick={() => setModal('approve')}><Check size={14} /> Approve</Button>
          </>}
          {!processing && inv.effective_decision === 'APPROVED' && inv.permissions.can_approve_exception &&
            <Button variant="danger" onClick={() => setModal('reverse')}><Undo2 size={14} /> Reverse approval</Button>}
          {!processing && inv.final_decision === 'REJECTED' && inv.permissions.can_approve_exception &&
            <Button onClick={() => setModal('reopen')}><RefreshCw size={14} /> Re-open</Button>}
          {inv.processing_status === 'FAILED' && can('review') && <Button variant="primary" onClick={reprocess}><RefreshCw size={14} /> Retry processing</Button>}
        </div>
      </div>
      <ErrorBox error={actionErr} />

      {/* ---------- decision banner */}
      {!processing && inv.decision_summary && (
        <div className={cx('mb-4 rounded-xl border p-4',
          inv.processing_status === 'FAILED' ? 'border-slate-300 bg-slate-50' :
            inv.effective_decision === 'APPROVED' ? 'border-emerald-200 bg-emerald-50/70' : inv.effective_decision === 'REJECTED' ? 'border-rose-200 bg-rose-50/70' : 'border-amber-200 bg-amber-50/70')}>
          <p className="text-sm font-medium text-slate-900">{inv.decision_summary}</p>
          {inv.next_action && <p className="mt-2 flex items-start gap-1.5 text-sm text-slate-700"><Lightbulb size={15} className="mt-0.5 shrink-0 text-amber-500" /><span><b>Recommended next action:</b> {inv.next_action}</span></p>}
          <p className="mt-2 text-xs text-slate-500">
            {inv.decision_detail?.counts && <>{inv.decision_detail.counts.passed} checks passed · {inv.decision_detail.counts.failed} failed · {inv.decision_detail.counts.not_applicable} not applicable · </>}
            Rule set v{inv.rule_version ?? '—'} · decided {fmtDateTime(inv.decided_at)}
            {inv.final_decision && <> · original system decision <b>{titleCase(inv.decision)}</b></>}
          </p>
          {isOpen && inv.permissions.can_approve && inv.permissions.approval_blocked_reason &&
            <p className="mt-2 text-xs font-medium text-slate-700">{inv.permissions.approval_blocked_reason}</p>}
        </div>
      )}
      {processing && <Card className="mb-4"><LiveRun runId={inv.latest_run_id!} onFinished={reload} /></Card>}

      <div className="grid gap-4 xl:grid-cols-2">
        {/* ---------- document */}
        <div className="xl:sticky xl:top-4 xl:self-start">
          <Card pad={false} className="h-[78vh] overflow-hidden">
            <DocumentViewer invoiceId={inv.id} pageCount={inv.document.page_count ?? 1} highlights={highlights} active={hover} rotated={rotatedPages} />
          </Card>
        </div>
        {/* ---------- tabs */}
        <div className="min-w-0">
          <div className="mb-3 flex gap-1 overflow-x-auto border-b border-slate-200" role="tablist">
            {([['decision', 'Decision & checks'], ['data', 'Extracted data'], ['workflow', 'Workflow runs'], ['comms', `Vendor messages (${inv.communications.length})`], ['audit', 'Audit & notes']] as const).map(([k, l]) => (
              <button key={k} role="tab" aria-selected={tab === k} onClick={() => setTab(k)}
                className={cx('-mb-px whitespace-nowrap border-b-2 px-3 py-2 text-sm font-medium', tab === k ? 'border-indigo-600 text-indigo-700' : 'border-transparent text-slate-500 hover:text-slate-800')}>{l}</button>
            ))}
          </div>

          {tab === 'decision' && (
            <div className="space-y-4">
              {failed.length > 0 && (
                <Card title={<span className="flex items-center gap-2"><ShieldAlert size={15} className="text-amber-600" />Issues found ({failed.length})</span>}>
                  <ul className="space-y-2">
                    {failed.map((r) => (
                      <li key={r.code} className="rounded-lg border border-slate-200 p-3">
                        <div className="flex flex-wrap items-center gap-2"><Badge tone={severityTone(r.severity)}>{r.severity === 'BLOCK' ? 'Blocking' : r.severity === 'REVIEW' ? 'Review required' : 'Warning'}</Badge>
                          <span className="text-sm font-medium text-slate-900">{r.name}</span><span className="font-mono text-[10px] text-slate-400">{r.code}</span></div>
                        <p className="mt-1 text-sm text-slate-700">{r.message}</p>
                        {(r.expected || r.actual) && <div className="mt-2 grid grid-cols-3 gap-2 text-xs">
                          <div className="rounded bg-slate-50 px-2 py-1"><p className="text-slate-400">Expected</p><p className="num font-medium">{r.expected ?? '—'}</p></div>
                          <div className="rounded bg-slate-50 px-2 py-1"><p className="text-slate-400">Actual</p><p className="num font-medium">{r.actual ?? '—'}</p></div>
                          <div className="rounded bg-slate-50 px-2 py-1"><p className="text-slate-400">Discrepancy</p><p className="num font-medium text-rose-700">{r.discrepancy ?? '—'}</p></div>
                        </div>}
                      </li>
                    ))}
                  </ul>
                </Card>
              )}
              {balance && inv.po && <POBalance b={balance} currency={inv.po.currency} po={inv.po.po_number} passed={inv.rules.find((r) => r.code === 'PO_BALANCE')?.outcome === 'PASS'} />}
              {inv.candidates.length > 0 && (
                <Card title="PO candidates (ranked, explainable)" pad={false}>
                  <Table head={['PO', 'Score', 'Why', '']}>
                    {inv.candidates.map((c) => (
                      <tr key={c.po_id} className={c.selected ? 'bg-indigo-50/50' : ''}>
                        <td className="px-4 py-2.5 align-top"><p className="font-mono text-xs font-medium">{c.po_number}</p><p className="text-[11px] text-slate-500">{c.description}</p>
                          <p className="text-[11px] text-slate-500">remaining {fmtMoney(c.remaining_amount, c.currency)}</p></td>
                        <td className="px-4 py-2.5 align-top"><span className="num text-sm font-semibold">{c.score}</span><div className="mt-1 h-1 w-16 rounded bg-slate-100"><div className="h-1 rounded bg-indigo-500" style={{ width: `${c.score}%` }} /></div></td>
                        <td className="px-4 py-2.5 align-top text-[11px] text-slate-600">{c.reasons.join(' · ')}</td>
                        <td className="px-4 py-2.5 align-top">{inv.permissions.can_review && isOpen && <Button size="sm" onClick={() => setModal({ po: c })}>Select</Button>}</td>
                      </tr>
                    ))}
                  </Table>
                  <p className="border-t border-slate-100 px-4 py-2 text-[11px] text-slate-500">Similarity only ranks candidates — it never approves an invoice on its own. A reviewer selects the PO, then all rules re-run against it.</p>
                </Card>
              )}
              {STAGE_ORDER.map((st) => {
                const rs = inv.rules.filter((r) => r.stage === st)
                if (!rs.length) return null
                const nf = rs.filter((r) => r.outcome === 'FAIL').length
                return (
                  <Card key={st} title={<span className="flex items-center gap-2">{titleCase(st)}{nf ? <Badge tone="amber">{nf} failed</Badge> : <Badge tone="green">passed</Badge>}</span>}>
                    <ChecksList checks={rs} />
                  </Card>
                )
              })}
              {inv.processing_status === 'FAILED' && <Card title="Processing error"><pre className="whitespace-pre-wrap text-xs text-slate-600">{JSON.stringify(inv.decision_detail, null, 2)}</pre></Card>}
            </div>
          )}

          {tab === 'data' && (
            <div className="space-y-4">
              <Card title="Header fields" actions={inv.extracted.quality && <Badge tone={inv.extracted.quality.score >= 70 ? 'green' : 'amber'}>Quality {inv.extracted.quality.score}/100</Badge>} pad={false}>
                <Table head={['Field', 'Value', 'Confidence', 'Source']}>
                  {FIELD_LABELS.map(([k, label]) => {
                    const f = inv.extracted.fields?.[k]
                    return (
                      <tr key={k} onMouseEnter={() => setHover(k)} onMouseLeave={() => setHover(null)} className="hover:bg-indigo-50/40">
                        <td className="px-4 py-2 text-xs text-slate-500">{label}</td>
                        <td className="px-4 py-2 font-medium text-slate-900">{f?.value ?? <span className="text-xs font-normal italic text-slate-400">not found</span>}
                          {f?.note && <p className="text-[11px] font-normal text-amber-700">{f.note}</p>}</td>
                        <td className="px-4 py-2">{f ? <Badge tone={f.confidence === 'HIGH' ? 'green' : f.confidence === 'MEDIUM' ? 'amber' : 'red'}>{f.confidence}</Badge> : <Badge tone="gray">MISSING</Badge>}</td>
                        <td className="px-4 py-2 text-[11px] text-slate-500">{f ? <>{titleCase(f.method)}{f.evidence?.page ? ` · p.${f.evidence.page}` : ''}{f.evidence?.ocr_confidence ? ` · OCR ${(f.evidence.ocr_confidence * 100).toFixed(0)}%` : ''}</> : ''}</td>
                      </tr>
                    )
                  })}
                </Table>
              </Card>
              <Card title={`Line items (${inv.lines.length})`} pad={false}>
                <Table head={['#', 'Description', 'Qty', 'Unit price', 'Amount', 'PO line']}>
                  {inv.lines.map((l, i) => {
                    const pl = inv.po?.lines.find((p: any) => p.id === l.matched_po_line_id) // eslint-disable-line @typescript-eslint/no-explicit-any
                    const priceDiff = pl && l.unit_price && Number(l.unit_price) > Number(pl.unit_price)
                    return (
                      <tr key={l.id} onMouseEnter={() => setHover(`line-${i}`)} onMouseLeave={() => setHover(null)} className="hover:bg-emerald-50/40">
                        <td className="px-4 py-2 text-xs text-slate-400">{l.line_no}</td>
                        <td className="px-4 py-2"><p className="text-slate-800">{l.description}</p>{l.item_code && <p className="font-mono text-[11px] text-slate-400">{l.item_code}</p>}</td>
                        <td className="num px-4 py-2 text-right">{l.quantity ?? '—'}</td>
                        <td className={cx('num px-4 py-2 text-right', priceDiff && 'font-semibold text-rose-700')}>{fmtMoney(l.unit_price, inv.currency)}</td>
                        <td className="num px-4 py-2 text-right">{fmtMoney(l.amount, inv.currency)}</td>
                        <td className="px-4 py-2 text-[11px] text-slate-500">{pl ? <>#{pl.line_no} · {fmtMoney(pl.unit_price, inv.po.currency)} × {pl.quantity}<br />invoiced so far {pl.invoiced_quantity}</> : <span className="text-amber-700">no match</span>}</td>
                      </tr>
                    )
                  })}
                </Table>
              </Card>
              {inv.extracted.quality && (
                <Card title="How extraction quality was scored">
                  <p className="mb-2 text-xs text-slate-500">{inv.extracted.quality.note}</p>
                  <div className="grid gap-2 sm:grid-cols-2">
                    {Object.entries(inv.extracted.quality.components ?? {}).map(([k, v]) => (
                      <div key={k} className="flex justify-between rounded bg-slate-50 px-3 py-1.5 text-xs"><span className="text-slate-600">{titleCase(k)}</span><span className="num font-medium">{String(v)}</span></div>
                    ))}
                  </div>
                  <p className="mt-2 text-xs text-slate-500">Classification: {titleCase(inv.extracted.classification?.type)} ({inv.extracted.classification?.confidence}) — {(inv.extracted.classification?.reasons ?? []).join('; ')} · Method: {inv.extraction_method}</p>
                </Card>
              )}
              {inv.corrections.length > 0 && (
                <Card title="Reviewer corrections (original values preserved)">
                  <ul className="space-y-1 text-xs">{inv.corrections.map((c: any, i: number) => <li key={i}><b>{titleCase(c.field)}</b>: <s className="text-slate-400">{c.from ?? '∅'}</s> → <b>{c.to}</b> by {c.by} — “{c.reason}” <span className="text-slate-400">{fmtDateTime(c.at)}</span></li>)}</ul> {/* eslint-disable-line @typescript-eslint/no-explicit-any */}
                </Card>
              )}
            </div>
          )}

          {tab === 'workflow' && (
            <div className="space-y-4">
              <div className="flex flex-wrap gap-2">
                {inv.runs.map((r) => (
                  <button key={r.id} onClick={() => setRunId(r.id)} className={cx('rounded-lg border px-3 py-1.5 text-left text-xs', latestRun === r.id ? 'border-indigo-300 bg-indigo-50' : 'border-slate-200 bg-white hover:bg-slate-50')}>
                    <p className="font-medium">Run #{r.id} · {titleCase(r.trigger)}</p><p className="text-slate-500">{titleCase(r.status)} {r.decision ? `· ${titleCase(r.decision)}` : ''} · {fmtDateTime(r.created_at)}</p>
                  </button>
                ))}
              </div>
              {latestRun && <Card><LiveRun key={latestRun} runId={latestRun} onFinished={reload} /></Card>}
            </div>
          )}

          {tab === 'comms' && (
            <div className="space-y-3">
              {inv.communications.length === 0 && <Card><p className="text-sm text-slate-500">No vendor messages for this invoice.</p></Card>}
              {inv.communications.map((c) => (
                <Card key={c.id} title={c.subject} actions={<Badge tone={c.status === 'SANDBOXED' || c.status === 'SENT' ? 'green' : c.status === 'PENDING_APPROVAL' ? 'amber' : 'gray'}>{titleCase(c.status)}</Badge>}>
                  <p className="mb-2 text-xs text-slate-500">To: {c.to_address ?? '(no address)'} · {titleCase(c.template)} · {fmtDateTime(c.created_at)}</p>
                  <pre className="whitespace-pre-wrap font-sans text-sm text-slate-700">{c.body}</pre>
                  {c.status === 'PENDING_APPROVAL' && <p className="mt-2 text-xs text-slate-500">Approve or edit in <Link to="/communications" className="text-indigo-600">Vendor messages</Link>.</p>}
                </Card>
              ))}
            </div>
          )}

          {tab === 'audit' && (
            <div className="space-y-4">
              <Card title="Notes" actions={inv.permissions.can_review && <Button size="sm" onClick={() => setModal('note')}>Add note</Button>}>
                {inv.notes.length === 0 ? <p className="text-sm text-slate-500">No notes.</p> :
                  <ul className="space-y-2">{inv.notes.map((n, i) => <li key={i} className="rounded bg-slate-50 p-2 text-sm"><p>{n.note}</p><p className="mt-1 text-[11px] text-slate-500">{n.author} · {fmtDateTime(n.created_at)}</p></li>)}</ul>}
              </Card>
              <Card title="Audit trail" pad={false}>
                <ul className="divide-y divide-slate-100">
                  {inv.audit.map((a) => (
                    <li key={a.id} className="px-4 py-2.5 text-sm">
                      <div className="flex justify-between gap-2"><span className="font-medium text-slate-800">{titleCase(a.action)}</span><span className="text-[11px] text-slate-400">{fmtDateTime(a.at)}</span></div>
                      <p className="text-xs text-slate-600">{a.summary}</p>
                      <p className="text-[11px] text-slate-400">{a.actor}{a.reason ? ` · reason: ${a.reason}` : ''}{a.correlation_id ? ` · corr ${a.correlation_id}` : ''}</p>
                    </li>
                  ))}
                </ul>
              </Card>
              {inv.related.length > 0 && <Card title="Related invoices">{inv.related.map((r: any) => <p key={r.id} className="text-sm"><Link className="text-indigo-600" to={`/invoices/${r.id}`}>{r.ref} {r.invoice_number}</Link> — {titleCase(r.relation)} ({r.source})</p>)}</Card> /* eslint-disable-line @typescript-eslint/no-explicit-any */}
            </div>
          )}
        </div>
      </div>

      {/* ---------- modals */}
      {(modal === 'approve' || modal === 'reject') &&
        <DecisionModal inv={inv} mode={modal === 'approve' ? 'APPROVED' : 'REJECTED'} onClose={() => setModal(null)} onDone={reload} />}
      {modal === 'fields' && <FieldsModal inv={inv} open onClose={() => setModal(null)} onSaved={() => { setModal(null); revalidate() }} />}
      <TextModal open={modal === 'reverse'} title="Reverse approval" onClose={() => setModal(null)} submitLabel="Reverse and release PO amount"
        hint="Use this only before payment. The reserved amount goes back to the purchase order and your reason is recorded."
        onSubmit={(t) => api.post(`/api/invoices/${inv.id}/reverse`, { note: t }).then(() => { setModal(null); reload() })} />
      {modal === 'reopen' && (
        <Modal open title="Re-open invoice" onClose={() => setModal(null)}>
          <p className="text-sm text-slate-600">The final decision is removed and the document is processed again from the start. The earlier decision stays in the audit trail.</p>
          <div className="mt-4 flex justify-end gap-2"><Button onClick={() => setModal(null)}>Cancel</Button>
            <Button variant="primary" onClick={() => { setModal(null); reprocess() }}>Re-open and process again</Button></div>
        </Modal>
      )}
      <TextModal open={modal === 'note'} title="Add review note" onClose={() => setModal(null)} submitLabel="Add note"
        onSubmit={(t) => api.post(`/api/invoices/${inv.id}/notes`, { note: t }).then(() => { setModal(null); reload() })} />
      <TextModal open={modal === 'clarify'} title="Request clarification from vendor" onClose={() => setModal(null)} submitLabel="Create draft (needs approval)"
        hint="A professional message is drafted from this text; it is sent only after an AP manager approves it (sandbox mode in demos)."
        onSubmit={(t) => api.post(`/api/invoices/${inv.id}/clarification`, { message: t }).then(() => { setModal(null); reload(); setTab('comms') })} />
      {typeof modal === 'object' && modal && 'po' in modal && (
        <TextModal open title={`Select ${modal.po.po_number}`} onClose={() => setModal(null)} submitLabel="Select PO and re-validate"
          hint="All rules (vendor, currency, prices, quantities, cumulative balance) re-run against the selected PO."
          onSubmit={(t) => api.post<{ run_id: number }>(`/api/invoices/${inv.id}/select-po`, { po_id: modal.po.po_id, reason: t }).then((r) => { setModal(null); setRunId(r.run_id); setTab('workflow'); reload() })} />
      )}
    </div>
  )
}

function POBalance({ b, currency, po, passed }: { b: Record<string, string>; currency: string; po: string; passed: boolean }) {
  const total = Number(b.po_total), committed = Number(b.committed), inv = Number(b.invoice_total)
  const scale = Math.max(total, committed + inv)
  const pct = (v: number) => `${(v / scale) * 100}%`
  const excess = Number(b.excess)
  return (
    <Card title={`Cumulative PO authorisation — ${po}`}>
      <div className="relative h-7 overflow-hidden rounded-md bg-slate-100">
        <div className="absolute inset-y-0 left-0 bg-slate-400" style={{ width: pct(committed) }} title="Previously committed" />
        <div className={cx('absolute inset-y-0', passed ? 'bg-emerald-500' : 'bg-rose-500')} style={{ left: pct(committed), width: pct(inv) }} title="This invoice" />
        <div className="absolute inset-y-0 w-0.5 bg-slate-900" style={{ left: pct(total) }} title="Authorised limit" />
      </div>
      <div className="mt-3 grid grid-cols-2 gap-2 text-xs sm:grid-cols-5">
        {[['Authorised', total], ['Previously committed', committed], ['Remaining', Number(b.remaining)], ['This invoice', inv], [excess > 0 ? 'Excess' : 'Headroom after', excess > 0 ? excess : Number(b.remaining) - inv]].map(([l, v]) => (
          <div key={l as string} className="rounded bg-slate-50 px-2 py-1.5"><p className="text-slate-500">{l}</p><p className={cx('num font-semibold', l === 'Excess' && 'text-rose-700')}>{fmtMoney(v as number, currency)}</p></div>
        ))}
      </div>
      <p className="mt-2 text-[11px] text-slate-500">Committed = invoices already approved against this PO. Approval reserves the amount atomically, so concurrent invoices can never over-spend the PO. Tolerance {fmtMoney(b.tolerance, currency)}.</p>
    </Card>
  )
}

function DecisionModal({ inv, mode, onClose, onDone }: { inv: Detail; mode: 'APPROVED' | 'REJECTED'; onClose: () => void; onDone: () => void }) {
  const [reason, setReason] = useState('')
  const [exception, setException] = useState(false)
  const [err, setErr] = useState<unknown>(null)
  const [busy, setBusy] = useState(false)
  const needs = inv.permissions.exception_required
  const submit = async () => {
    setBusy(true); setErr(null)
    try { await api.post(`/api/invoices/${inv.id}/decision`, { decision: mode, reason, exception }); onClose(); onDone() } catch (e) { setErr(e) } finally { setBusy(false) }
  }
  return (
    <Modal open title={mode === 'APPROVED' ? 'Approve invoice' : 'Reject invoice'} onClose={onClose}>
      <div className="space-y-3">
        <p className="text-sm text-slate-600">{inv.vendor?.name ?? inv.vendor_name_raw} · {inv.invoice_number} · <b>{fmtMoney(inv.total_amount, inv.currency)}</b></p>
        {mode === 'APPROVED' && needs.length > 0 && (
          <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
            <p className="font-medium">Approving overrides failed controls: {needs.join(', ')}</p>
            {inv.permissions.can_approve_exception ? (
              <label className="mt-2 flex items-start gap-2"><input type="checkbox" checked={exception} onChange={(e) => setException(e.target.checked)} className="mt-1" />
                <span>I authorise this as a documented exception. It will be recorded in the audit trail with my identity and reason.</span></label>
            ) : <p className="mt-1">Only an AP manager can authorise this exception. Correct the data and re-validate, or reject.</p>}
          </div>
        )}
        <Field label="Reason (required, recorded in audit trail)">
          <textarea className={inputCls} rows={3} value={reason} onChange={(e) => setReason(e.target.value)} placeholder={mode === 'APPROVED' ? 'e.g. Verified with requester; PO amendment #A-17 approved' : 'e.g. Duplicate of invoice already paid'} />
        </Field>
        <ErrorBox error={err} />
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Cancel</Button>
          <Button variant={mode === 'APPROVED' ? 'success' : 'danger'} loading={busy} disabled={reason.trim().length < 5 || (mode === 'APPROVED' && needs.length > 0 && !exception)} onClick={submit}>
            {mode === 'APPROVED' ? 'Approve' : 'Reject'}
          </Button>
        </div>
      </div>
    </Modal>
  )
}

const EDIT_FIELDS: [string, string, string][] = [
  ['invoice_number', 'Invoice number', 'text'], ['invoice_date', 'Invoice date', 'date'], ['due_date', 'Due date', 'date'],
  ['vendor_name_raw', 'Vendor name', 'text'], ['vendor_tax_id', 'Vendor tax ID', 'text'], ['po_number_raw', 'PO reference', 'text'],
  ['currency', 'Currency', 'text'], ['subtotal', 'Subtotal', 'text'], ['tax_amount', 'Tax', 'text'], ['total_amount', 'Total', 'text'],
  ['bank_account', 'Bank account', 'text'],
]
function FieldsModal({ inv, open, onClose, onSaved }: { inv: Detail; open: boolean; onClose: () => void; onSaved: () => void }) {
  const init = Object.fromEntries(EDIT_FIELDS.map(([k]) => [k, (inv as any)[k] ?? ''])) // eslint-disable-line @typescript-eslint/no-explicit-any
  const [vals, setVals] = useState<Record<string, string>>(init)
  const [reason, setReason] = useState('')
  const [err, setErr] = useState<unknown>(null)
  if (!open) return null
  const changes = Object.fromEntries(Object.entries(vals).filter(([k, v]) => String(init[k] ?? '') !== v))
  const save = async () => {
    setErr(null)
    try { await api.patch(`/api/invoices/${inv.id}/fields`, { changes, reason }); onSaved() } catch (e) { setErr(e) }
  }
  return (
    <Modal open wide title="Correct extracted data" onClose={onClose}>
      <p className="mb-3 text-sm text-slate-600">Compare with the document. Original values are kept; every change records you and your reason. Validation re-runs after saving.</p>
      <div className="grid gap-3 sm:grid-cols-2">
        {EDIT_FIELDS.map(([k, label, type]) => (
          <Field key={k} label={label}>
            <input type={type} className={cx(inputCls, changes[k] !== undefined && 'ring-2 ring-amber-400')} value={vals[k] ?? ''} onChange={(e) => setVals({ ...vals, [k]: e.target.value })} />
          </Field>
        ))}
      </div>
      <div className="mt-3"><Field label="Reason for correction"><input className={inputCls} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. OCR misread total; verified against scan" /></Field></div>
      <div className="mt-3"><ErrorBox error={err} /></div>
      <div className="mt-4 flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={!Object.keys(changes).length || reason.trim().length < 3} onClick={save}>Save {Object.keys(changes).length} change(s) & re-validate</Button></div>
    </Modal>
  )
}

function TextModal({ open, title, onClose, onSubmit, submitLabel, hint }: { open: boolean; title: string; onClose: () => void; onSubmit: (t: string) => Promise<unknown>; submitLabel: string; hint?: string }) {
  const [t, setT] = useState('')
  const [err, setErr] = useState<unknown>(null)
  const [busy, setBusy] = useState(false)
  if (!open) return null
  return (
    <Modal open title={title} onClose={onClose}>
      {hint && <p className="mb-2 text-sm text-slate-600">{hint}</p>}
      <textarea className={inputCls} rows={4} value={t} onChange={(e) => setT(e.target.value)} />
      <div className="mt-2"><ErrorBox error={err} /></div>
      <div className="mt-3 flex justify-end gap-2"><Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={busy} disabled={t.trim().length < 3} onClick={async () => { setBusy(true); setErr(null); try { await onSubmit(t) } catch (e) { setErr(e) } finally { setBusy(false) } }}>{submitLabel}</Button></div>
    </Modal>
  )
}

export { fmtDate }
