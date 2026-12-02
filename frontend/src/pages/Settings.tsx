import { useEffect, useState } from 'react'
import { api } from '../api'
import { useAuth } from '../auth'
import { Badge, Button, Card, ErrorBox, Field, PageHeader, Spinner, Table, fmtDateTime, inputCls, severityTone, titleCase, useFetch } from '../components/ui'

type Rules = {
  active_version: number
  config: { tolerances: Record<string, number>; thresholds: Record<string, any>; policies: Record<string, boolean>; severity_overrides: Record<string, string> } // eslint-disable-line @typescript-eslint/no-explicit-any
  catalog: { code: string; name: string; stage: string; default_severity: string; severity: string; description: string }[]
  versions: { version: number; active: boolean; note: string; created_by: string; created_at: string }[]
}

const TOL_LABELS: Record<string, string> = {
  price_pct: 'Unit price tolerance (% above PO price)', qty_pct: 'Quantity tolerance (% above PO qty)',
  po_amount_pct: 'PO balance tolerance (% of PO total)', po_amount_abs_max: 'PO balance tolerance cap (absolute)', rounding_abs: 'Arithmetic rounding tolerance (absolute)',
}

export default function Settings() {
  const { can } = useAuth()
  const rules = useFetch(() => api.get<Rules>('/api/settings/rules'), [])
  const integ = useFetch(() => api.get<Record<string, any>>('/api/settings/integrations'), []) // eslint-disable-line @typescript-eslint/no-explicit-any
  const [cfg, setCfg] = useState<Rules['config'] | null>(null)
  const [note, setNote] = useState('')
  const [msg, setMsg] = useState<string | null>(null)
  const [err, setErr] = useState<unknown>(null)
  useEffect(() => { if (rules.data) setCfg(structuredClone(rules.data.config)) }, [rules.data])
  if (rules.loading || !cfg || !rules.data) return <Spinner />
  const editable = can('manage_rules')
  const save = async () => {
    setErr(null)
    try { const r = await api.post<{ active_version: number }>('/api/settings/rules', { config: cfg, note }); setMsg(`Rule set v${r.active_version} activated. New decisions record this version.`); setNote(''); rules.reload() } catch (e) { setErr(e) }
  }
  const num = (path: 'tolerances' | 'thresholds', k: string) => (
    <input type="number" step="0.01" disabled={!editable} className={inputCls} value={cfg[path][k]}
      onChange={(e) => setCfg({ ...cfg, [path]: { ...cfg[path], [k]: Number(e.target.value) } })} />
  )
  return (
    <div>
      <PageHeader title="Rules & settings" subtitle={<>Business rules are deterministic, versioned and auditable. Active rule set: <b>v{rules.data.active_version}</b>. {!editable && 'Read-only for your role (admin can edit).'}</>} />
      {msg && <p className="mb-3 rounded-lg bg-emerald-50 px-3 py-2 text-sm text-emerald-800">{msg}</p>}
      <ErrorBox error={err} />
      <div className="grid gap-4 lg:grid-cols-3">
        <Card title="Tolerances">
          <div className="space-y-3">{Object.keys(cfg.tolerances).map((k) => <Field key={k} label={TOL_LABELS[k] ?? k}>{num('tolerances', k)}</Field>)}</div>
        </Card>
        <Card title="Thresholds">
          <div className="space-y-3">
            <Field label="Minimum extraction quality (0-100)">{num('thresholds', 'min_extraction_quality')}</Field>
            <Field label="Max invoice age (days)">{num('thresholds', 'max_invoice_age_days')}</Field>
            <Field label="Near-duplicate window (days)">{num('thresholds', 'near_duplicate_window_days')}</Field>
            <Field label="PO candidate minimum score">{num('thresholds', 'candidate_min_score')}</Field>
            <Field label="PO candidate ambiguity margin">{num('thresholds', 'candidate_ambiguity_margin')}</Field>
            <Field label="Auto-approval limit (INR)">
              <input type="number" disabled={!editable} className={inputCls} value={cfg.thresholds.auto_approve_limit.INR}
                onChange={(e) => setCfg({ ...cfg, thresholds: { ...cfg.thresholds, auto_approve_limit: { ...cfg.thresholds.auto_approve_limit, INR: Number(e.target.value) } } })} />
            </Field>
          </div>
        </Card>
        <Card title="Policies">
          <div className="space-y-3 text-sm">
            {Object.entries(cfg.policies).map(([k, v]) => (
              <label key={k} className="flex items-start gap-2"><input type="checkbox" disabled={!editable} checked={v} className="mt-1"
                onChange={(e) => setCfg({ ...cfg, policies: { ...cfg.policies, [k]: e.target.checked } })} /><span>{titleCase(k)}</span></label>
            ))}
            <p className="text-xs text-slate-500">“Allow auto approve inferred PO” is off by default: a PO found by similarity alone never auto-approves an invoice.</p>
          </div>
          {editable && (
            <div className="mt-5 space-y-2 border-t border-slate-100 pt-4">
              <Field label="Change note (required)"><input className={inputCls} value={note} onChange={(e) => setNote(e.target.value)} placeholder="e.g. Raise price tolerance for Q1 commodity volatility" /></Field>
              <Button variant="primary" disabled={note.length < 3} onClick={save}>Activate as v{rules.data.active_version + 1}</Button>
            </div>
          )}
        </Card>
      </div>
      <Card className="mt-4" title="Rule catalogue & precedence" pad={false}
        actions={<span className="text-[11px] text-slate-500">BLOCK → Rejected · REVIEW → Needs review · WARN/INFO → noted, does not stop approval</span>}>
        <Table head={['Code', 'Rule', 'Stage', 'Severity', 'Description']}>
          {rules.data.catalog.map((r) => (
            <tr key={r.code}>
              <td className="px-4 py-2 font-mono text-[11px]">{r.code}</td><td className="px-4 py-2 text-sm font-medium">{r.name}</td>
              <td className="px-4 py-2 text-xs text-slate-500">{titleCase(r.stage)}</td>
              <td className="px-4 py-2">
                {editable ? (
                  <select className="rounded border border-slate-300 px-1 py-0.5 text-xs" value={cfg.severity_overrides[r.code] ?? r.default_severity}
                    onChange={(e) => setCfg({ ...cfg, severity_overrides: { ...cfg.severity_overrides, [r.code]: e.target.value } })}>
                    {['BLOCK', 'REVIEW', 'WARN', 'INFO'].map((s) => <option key={s}>{s}</option>)}
                  </select>
                ) : <Badge tone={severityTone(r.severity)}>{r.severity}</Badge>}
              </td>
              <td className="px-4 py-2 text-xs text-slate-600">{r.description}</td>
            </tr>
          ))}
        </Table>
      </Card>
      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <Card title="Rule-set versions" pad={false}>
          <Table head={['Version', 'Note', 'By', 'When']}>
            {rules.data.versions.map((v) => <tr key={v.version}><td className="px-4 py-2">v{v.version} {v.active && <Badge tone="green">active</Badge>}</td><td className="px-4 py-2 text-xs">{v.note}</td><td className="px-4 py-2 text-xs">{v.created_by}</td><td className="px-4 py-2 text-xs">{fmtDateTime(v.created_at)}</td></tr>)}
          </Table>
        </Card>
        <Card title="Integrations (secrets are never displayed)">
          {integ.data ? (
            <dl className="space-y-2 text-sm">
              <div className="flex justify-between"><dt className="text-slate-500">LLM extraction</dt><dd>{integ.data.llm.configured ? <Badge tone="green">{integ.data.llm.model}</Badge> : <Badge tone="amber">not configured — layout parser only</Badge>}</dd></div>
              <div className="flex justify-between"><dt className="text-slate-500">OCR</dt><dd className="text-right text-xs">{integ.data.ocr.engine}</dd></div>
              <div className="flex justify-between"><dt className="text-slate-500">Inbound email (IMAP)</dt><dd>{integ.data.email_inbound.imap_configured ? <Badge tone="green">{integ.data.email_inbound.user}</Badge> : <Badge tone="amber">not configured</Badge>}</dd></div>
              <div className="flex justify-between"><dt className="text-slate-500">Outbound email</dt><dd><Badge tone="blue">{integ.data.email_outbound.mode}</Badge></dd></div>
              <div className="flex justify-between"><dt className="text-slate-500">Database</dt><dd className="text-xs">{integ.data.database.type}</dd></div>
              <div className="flex justify-between"><dt className="text-slate-500">Limits</dt><dd className="text-xs">{integ.data.limits.max_upload_mb} MB · {integ.data.limits.max_pages} pages · {integ.data.limits.worker_threads} workers · {integ.data.limits.job_max_attempts} attempts</dd></div>
              <div className="flex justify-between"><dt className="text-slate-500">Environment</dt><dd className="text-xs">{integ.data.environment}</dd></div>
            </dl>
          ) : <Spinner />}
        </Card>
      </div>
    </div>
  )
}
