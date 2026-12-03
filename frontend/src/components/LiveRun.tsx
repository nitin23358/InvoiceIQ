import { useEffect, useMemo, useRef, useState } from 'react'
import { AlertTriangle, Check, ChevronDown, ChevronRight, CircleDashed, Loader2, MinusCircle, RotateCcw, X } from 'lucide-react'
import { ApiError, api, withToken, type Run, type WorkflowEvent } from '../api'
import { Badge, cx, fmtDateTime, fmtMs, severityTone, titleCase } from './ui'

export const STAGES = [
  'RECEIVED', 'QUEUED', 'DOCUMENT_VALIDATION', 'TEXT_EXTRACTION', 'OCR_PROCESSING', 'CLASSIFICATION',
  'STRUCTURED_EXTRACTION', 'FIELD_VALIDATION', 'VENDOR_VERIFICATION', 'DUPLICATE_CHECK', 'PO_MATCHING',
  'FINANCIAL_VALIDATION', 'DECISION_GENERATION', 'COMPLETED',
]
const STAGE_HELP: Record<string, string> = {
  RECEIVED: 'File received and stored (content hash recorded)',
  QUEUED: 'Durable job queued for a worker',
  DOCUMENT_VALIDATION: 'File signature, encryption, page and integrity checks',
  TEXT_EXTRACTION: 'Read the embedded PDF text layer',
  OCR_PROCESSING: 'OCR for scanned / image pages (rotation + deskew)',
  CLASSIFICATION: 'Invoice, credit note, PO, receipt or other',
  STRUCTURED_EXTRACTION: 'Fields + line items with source evidence',
  FIELD_VALIDATION: 'Required fields, dates and arithmetic',
  VENDOR_VERIFICATION: 'Vendor master, status and bank details',
  DUPLICATE_CHECK: 'File hash, invoice number, near-duplicates',
  PO_MATCHING: 'Exact → normalised → ranked candidates',
  FINANCIAL_VALIDATION: 'Prices, quantities, cumulative PO balance',
  DECISION_GENERATION: 'Deterministic decision + explanation',
  COMPLETED: 'Workflow finished',
}

type StageState = { status: 'pending' | 'running' | 'done' | 'skipped' | 'failed' | 'retrying'; ev?: WorkflowEvent; started?: WorkflowEvent; retries: WorkflowEvent[] }

export function useRunStream(runId: number | null | undefined) {
  const [events, setEvents] = useState<WorkflowEvent[]>([])
  const [run, setRun] = useState<Run | null>(null)
  const [live, setLive] = useState(false)
  const [lost, setLost] = useState(false)
  useEffect(() => {
    if (!runId) return
    setLost(false)
    setEvents([])
    setRun(null)
    const es = new EventSource(withToken(`/api/runs/${runId}/stream`))
    let timer: number | undefined
    let stopped = false
    // Fallback when streaming breaks (proxy, network blip, server restart): poll the same persisted events until the run ends.
    const poll = () => {
      api.get<Run & { events: WorkflowEvent[] }>(`/api/runs/${runId}`).then((r) => {
        if (stopped) return
        setEvents(r.events); setRun(r)
        if (r.status === 'COMPLETED' || r.status === 'FAILED') setLive(false)
        else timer = window.setTimeout(poll, 1000)
      }).catch((e) => {
        if (stopped) return
        // The run is gone: the demo was reset, or a host without a persistent disk restarted
        if (e instanceof ApiError && e.status === 404) { setLive(false); setLost(true) }
        else timer = window.setTimeout(poll, 2000)
      })
    }
    setLive(true)
    es.addEventListener('stage', (e) => {
      const ev = JSON.parse((e as MessageEvent).data) as WorkflowEvent
      setEvents((prev) => (prev.some((p) => p.seq === ev.seq) ? prev : [...prev, ev]))
    })
    es.addEventListener('run', (e) => setRun(JSON.parse((e as MessageEvent).data)))
    es.addEventListener('done', (e) => {
      setRun(JSON.parse((e as MessageEvent).data))
      setLive(false)
      es.close()
    })
    es.onerror = () => {
      es.close()
      if (!stopped) poll()
    }
    return () => { stopped = true; window.clearTimeout(timer); es.close() }
  }, [runId])
  return { events, run, live, lost }
}

function deriveStages(events: WorkflowEvent[]) {
  const m: Record<string, StageState> = {}
  for (const s of STAGES) m[s] = { status: 'pending', retries: [] }
  let failedEv: WorkflowEvent | undefined
  for (const e of events) {
    if (e.stage === 'FAILED') { failedEv = e; continue }
    const st = m[e.stage] ?? (m[e.stage] = { status: 'pending', retries: [] })
    if (e.status === 'STARTED') { st.status = 'running'; st.started = e }
    else if (e.status === 'COMPLETED') { st.status = 'done'; st.ev = e }
    else if (e.status === 'SKIPPED') { st.status = 'skipped'; st.ev = e }
    else if (e.status === 'FAILED') { st.status = 'failed'; st.ev = e }
    else if (e.status === 'RETRYING') { st.status = 'retrying'; st.retries.push(e) }
  }
  return { m, failedEv }
}

export function LiveRun({ runId, compact = false, onFinished }: { runId: number; compact?: boolean; onFinished?: (run: Run) => void }) {
  const { events, run, live, lost } = useRunStream(runId)
  const { m, failedEv } = useMemo(() => deriveStages(events), [events])
  const [open, setOpen] = useState<Record<string, boolean>>({})
  const notified = useRef(false)
  useEffect(() => {
    if (run && (run.status === 'COMPLETED' || run.status === 'FAILED') && !notified.current) {
      notified.current = true
      onFinished?.(run)
    }
  }, [run, onFinished])
  const isRerun = run?.trigger === 'RERUN'
  const first = events[0]?.created_at
  const last = events[events.length - 1]?.created_at
  const elapsed = first && last ? new Date(last + 'Z').getTime() - new Date(first + 'Z').getTime() : null
  const decision = (events.find((e) => e.stage === 'DECISION_GENERATION' && e.status === 'COMPLETED')?.data as { decision?: string } | null)?.decision

  if (lost) return (
    <p className="rounded bg-amber-50 px-3 py-2 text-sm text-amber-800">
      This run no longer exists: the demo data was reset or the server restarted. Please submit the document again.
    </p>
  )
  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center gap-2 text-xs text-slate-500">
        {live ? (
          <span className="inline-flex items-center gap-1.5 rounded-full bg-indigo-50 px-2 py-0.5 font-medium text-indigo-700">
            <span className="h-1.5 w-1.5 rounded-full bg-indigo-500 pulse-ring" /> Live · streaming backend events
          </span>
        ) : (
          <Badge tone={run?.status === 'FAILED' ? 'red' : 'green'}>{run ? titleCase(run.status) : 'Loading'}</Badge>
        )}
        {run && <span>Run #{run.id} · {titleCase(run.trigger)} · attempt {run.attempt} · rules v{run.rule_version ?? '—'}</span>}
        {run && <span className="font-mono">corr {run.correlation_id}</span>}
        {elapsed !== null && <span>· elapsed {fmtMs(elapsed)}</span>}
        {decision && <Badge tone={decision === 'APPROVED' ? 'green' : decision === 'REJECTED' ? 'red' : 'amber'}>{titleCase(decision)}</Badge>}
      </div>
      <ol className="relative">
        {STAGES.map((s, i) => {
          const st = m[s]
          if (isRerun && st.status === 'pending' && ['DOCUMENT_VALIDATION', 'TEXT_EXTRACTION', 'OCR_PROCESSING', 'CLASSIFICATION'].includes(s)) return null
          const ev = st.ev
          const expanded = open[s] ?? false
          const hasData = !!ev?.data && Object.keys(ev.data).length > 0
          return (
            <li key={s} className="relative flex gap-3 pb-3 last:pb-0">
              {i < STAGES.length - 1 && <span className="absolute left-[11px] top-6 h-[calc(100%-12px)] w-px bg-slate-200" />}
              <StageIcon status={st.status} level={ev?.level} />
              <div className="min-w-0 flex-1">
                <button type="button" disabled={!hasData} onClick={() => setOpen((o) => ({ ...o, [s]: !expanded }))}
                  className={cx('flex w-full items-start justify-between gap-2 text-left', hasData && 'cursor-pointer')}>
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <span className={cx('text-sm font-medium', st.status === 'pending' ? 'text-slate-400' : 'text-slate-900')}>{titleCase(s)}</span>
                      {st.status === 'skipped' && <Badge>skipped</Badge>}
                      {st.retries.length > 0 && <Badge tone="amber"><RotateCcw size={10} /> {st.retries.length} retry</Badge>}
                      {hasData && (expanded ? <ChevronDown size={14} className="text-slate-400" /> : <ChevronRight size={14} className="text-slate-400" />)}
                    </div>
                    <p className={cx('mt-0.5 text-xs', ev?.level === 'error' ? 'text-rose-600' : ev?.level === 'warn' ? 'text-amber-700' : 'text-slate-500')}>
                      {ev?.message || (st.status === 'running' ? 'Running…' : !compact ? STAGE_HELP[s] : '')}
                    </p>
                    {st.retries.map((r) => <p key={r.seq} className="mt-0.5 text-xs text-amber-700">↻ {r.message}</p>)}
                  </div>
                  <div className="shrink-0 text-right text-[11px] text-slate-400 num">
                    {ev?.duration_ms !== null && ev?.duration_ms !== undefined && <div className="font-medium text-slate-600">{fmtMs(ev.duration_ms)}</div>}
                    {(ev || st.started) && <div>{fmtDateTime((ev ?? st.started)!.created_at).split(', ')[1]}</div>}
                  </div>
                </button>
                {expanded && ev?.data && <div className="mt-2 slide-in"><StageData stage={s} data={ev.data} /></div>}
              </div>
            </li>
          )
        })}
        {failedEv && (
          <li className="relative flex gap-3">
            <StageIcon status="failed" />
            <div>
              <p className="text-sm font-medium text-rose-700">Failed</p>
              <p className="text-xs text-rose-600">{failedEv.message}</p>
            </div>
          </li>
        )}
      </ol>
    </div>
  )
}

function StageIcon({ status, level }: { status: StageState['status']; level?: string }) {
  const base = 'relative z-10 mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full'
  if (status === 'done') {
    if (level === 'error') return <span className={cx(base, 'bg-rose-100 text-rose-600')}><X size={13} /></span>
    if (level === 'warn') return <span className={cx(base, 'bg-amber-100 text-amber-600')}><AlertTriangle size={12} /></span>
    return <span className={cx(base, 'bg-emerald-100 text-emerald-600')}><Check size={13} /></span>
  }
  if (status === 'running') return <span className={cx(base, 'bg-indigo-100 text-indigo-600 pulse-ring')}><Loader2 size={13} className="animate-spin" /></span>
  if (status === 'retrying') return <span className={cx(base, 'bg-amber-100 text-amber-600')}><RotateCcw size={12} /></span>
  if (status === 'failed') return <span className={cx(base, 'bg-rose-100 text-rose-600')}><X size={13} /></span>
  if (status === 'skipped') return <span className={cx(base, 'bg-slate-100 text-slate-400')}><MinusCircle size={13} /></span>
  return <span className={cx(base, 'bg-white text-slate-300 ring-1 ring-slate-200')}><CircleDashed size={13} /></span>
}

type Check = { code: string; name: string; outcome: string; severity: string; message: string; expected?: string | null; actual?: string | null; discrepancy?: string | null }

export function ChecksList({ checks }: { checks: Check[] }) {
  return (
    <ul className="divide-y divide-slate-100 rounded-lg border border-slate-200 bg-white">
      {checks.map((c) => (
        <li key={c.code} className="flex items-start gap-2 px-3 py-2 text-xs">
          <span className="mt-0.5">
            {c.outcome === 'PASS' ? <Check size={13} className="text-emerald-600" /> : c.outcome === 'NA' ? <MinusCircle size={13} className="text-slate-300" /> :
              <X size={13} className={c.severity === 'BLOCK' ? 'text-rose-600' : c.severity === 'REVIEW' ? 'text-amber-600' : 'text-sky-600'} />}
          </span>
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="font-medium text-slate-800">{c.name}</span>
              <span className="font-mono text-[10px] text-slate-400">{c.code}</span>
              {c.outcome === 'FAIL' && <Badge tone={severityTone(c.severity)}>{c.severity}</Badge>}
            </div>
            <p className={cx('mt-0.5', c.outcome === 'NA' ? 'text-slate-400' : 'text-slate-600')}>{c.message}</p>
            {c.outcome === 'FAIL' && (c.expected || c.actual) && (
              <p className="mt-0.5 font-mono text-[11px] text-slate-500">expected {c.expected ?? '—'} · actual {c.actual ?? '—'}{c.discrepancy ? ` · Δ ${c.discrepancy}` : ''}</p>
            )}
          </div>
        </li>
      ))}
    </ul>
  )
}

function StageData({ stage, data }: { stage: string; data: Record<string, unknown> }) {
  const d = data as Record<string, any> // eslint-disable-line @typescript-eslint/no-explicit-any
  return (
    <div className="space-y-2 rounded-lg bg-slate-50 p-3 text-xs">
      {stage === 'STRUCTURED_EXTRACTION' && d.fields && (
        <div className="grid gap-x-6 gap-y-1 sm:grid-cols-2">
          {Object.entries(d.fields as Record<string, { value: string; confidence: string; method: string }>).map(([k, v]) => (
            <div key={k} className="flex items-center justify-between gap-2 border-b border-slate-200/70 py-1">
              <span className="text-slate-500">{titleCase(k)}</span>
              <span className="flex items-center gap-1.5 truncate font-medium text-slate-800">
                <span className="truncate">{String(v.value)}</span>
                <Badge tone={v.confidence === 'HIGH' ? 'green' : v.confidence === 'MEDIUM' ? 'amber' : 'red'}>{v.confidence}</Badge>
              </span>
            </div>
          ))}
        </div>
      )}
      {stage === 'STRUCTURED_EXTRACTION' && d.quality && (
        <p className="text-slate-600">Quality {d.quality.score}/100 — {Object.entries(d.quality.components ?? {}).map(([k, v]) => `${titleCase(k)} ${v}`).join(' · ')}</p>
      )}
      {stage === 'OCR_PROCESSING' && Array.isArray(d.pages) && (
        <ul className="space-y-0.5">{d.pages.map((p: any) => ( // eslint-disable-line @typescript-eslint/no-explicit-any
          <li key={p.page}>Page {p.page}: {p.char_count} chars, confidence {(p.ocr_confidence * 100).toFixed(1)}%{p.rotation_corrected ? `, rotated ${p.rotation_corrected}°` : ''}{p.deskew_degrees ? `, deskewed ${p.deskew_degrees}°` : ''}</li>
        ))}<li className="text-slate-400">{d.engine}</li></ul>
      )}
      {stage === 'PO_MATCHING' && Array.isArray(d.candidates) && d.candidates.length > 0 && (
        <div>
          <p className="mb-1 font-medium text-slate-700">Ranked PO candidates</p>
          {d.candidates.map((c: any, i: number) => ( // eslint-disable-line @typescript-eslint/no-explicit-any
            <div key={c.po} className="mb-1 rounded border border-slate-200 bg-white p-2">
              <div className="flex justify-between font-medium"><span>#{i + 1} {c.po}</span><span className="num">{c.score}</span></div>
              <p className="text-slate-500">{c.reasons.join(' · ')}</p>
            </div>
          ))}
        </div>
      )}
      {stage === 'VENDOR_VERIFICATION' && d.vendor && <p className="text-slate-700">Vendor: <b>{d.vendor}</b> ({d.vendor_code}) via {titleCase(d.method)}</p>}
      {stage === 'FINANCIAL_VALIDATION' && d.po_balance && (
        <p className="text-slate-700">PO balance before decision — authorised {d.po_balance.authorised}, committed {d.po_balance.committed}, remaining {d.po_balance.remaining} {d.po_balance.currency}</p>
      )}
      {stage === 'DECISION_GENERATION' && <p className="text-slate-700"><b>Next action:</b> {d.next_action}{d.po_commitment ? ` — ${d.po_commitment}` : ''}</p>}
      {Array.isArray(d.checks) && <ChecksList checks={d.checks} />}
      {!['STRUCTURED_EXTRACTION', 'OCR_PROCESSING', 'PO_MATCHING', 'VENDOR_VERIFICATION', 'FINANCIAL_VALIDATION', 'DECISION_GENERATION', 'FIELD_VALIDATION', 'DUPLICATE_CHECK'].includes(stage) && (
        <pre className="overflow-auto whitespace-pre-wrap font-mono text-[11px] text-slate-600">{JSON.stringify(d, null, 2)}</pre>
      )}
    </div>
  )
}
