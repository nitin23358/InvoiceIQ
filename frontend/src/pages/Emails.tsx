import { useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { CornerUpRight, Mail, Paperclip, RefreshCw, Upload } from 'lucide-react'
import { api, type InvoiceRow } from '../api'
import { useAuth } from '../auth'
import { Badge, Button, Card, DecisionBadge, Empty, ErrorBox, PageHeader, Spinner, fmtDateTime, titleCase, useFetch } from '../components/ui'

type Email = { id: number; message_id: string; channel: string; from_address: string | null; from_name: string | null; subject: string | null
  received_at: string | null; body_preview: string | null; is_forwarded: boolean; status: string
  attachments: { id: number; filename: string; content_type: string; size: number; status: string; reason: string | null; invoice_id: number | null; invoice: InvoiceRow | null }[] }
type Status = { imap_configured: boolean; imap_enabled: boolean; imap_host: string | null; imap_user: string | null; imap_folder: string; poll_seconds: number
  last_poll: { at: string | null; result: Record<string, unknown> | null }; outbound_mode: string; smtp_configured: boolean }

const STATUS_TONE: Record<string, string> = { PROCESSED: 'green', NO_ATTACHMENTS: 'amber', NO_SUPPORTED_ATTACHMENTS: 'amber', ERROR: 'red', RECEIVED: 'blue' }

export default function Emails() {
  const { can } = useAuth()
  const emails = useFetch(() => api.get<Email[]>('/api/emails'), [], 4000)
  const status = useFetch(() => api.get<Status>('/api/emails/status'), [])
  const [msg, setMsg] = useState<string | null>(null)
  const [err, setErr] = useState<unknown>(null)
  const ref = useRef<HTMLInputElement>(null)
  const ingest = async (files: FileList | null) => {
    if (!files?.length) return
    const fd = new FormData()
    Array.from(files).forEach((f) => fd.append('files', f))
    setErr(null)
    try {
      const r = await api.upload<{ filename: string; status: string; invoices: unknown[] }[]>('/api/emails/ingest-eml', fd)
      setMsg(r.map((x) => `${x.filename}: ${titleCase(x.status)} (${x.invoices.length} invoice(s) queued)`).join(' · '))
      emails.reload()
    } catch (e) { setErr(e) }
  }
  const poll = async () => {
    setErr(null)
    try { const r = await api.post<Record<string, unknown>>('/api/emails/poll'); setMsg(`IMAP poll: ${JSON.stringify(r)}`); emails.reload(); status.reload() } catch (e) { setErr(e) }
  }
  const s = status.data
  return (
    <div>
      <PageHeader title="Email inbox" subtitle="Vendor emails received by the AP mailbox. Each message is processed once (Message-ID idempotency); every attachment is validated and linked to its invoice decision."
        actions={can('upload') && <>
          <Button onClick={() => ref.current?.click()}><Upload size={14} /> Ingest .eml file</Button>
          <Button variant="primary" onClick={poll} disabled={!s?.imap_configured} title={s?.imap_configured ? '' : 'Configure IMAP in .env'}><RefreshCw size={14} /> Poll mailbox now</Button>
          <input ref={ref} type="file" accept=".eml,message/rfc822" multiple hidden onChange={(e) => { ingest(e.target.files); e.target.value = '' }} />
        </>} />
      {s && (
        <div className="mb-4 grid gap-3 md:grid-cols-2">
          <div className={`rounded-xl border p-3 text-sm ${s.imap_configured ? 'border-emerald-200 bg-emerald-50/60' : 'border-amber-200 bg-amber-50/60'}`}>
            <p className="font-medium text-slate-900">Inbound: IMAP over TLS {s.imap_configured ? <Badge tone="green">configured</Badge> : <Badge tone="amber">not configured</Badge>}</p>
            <p className="mt-1 text-xs text-slate-600">{s.imap_configured ? <>{s.imap_user} @ {s.imap_host} · folder {s.imap_folder} · {s.imap_enabled ? `auto-poll every ${s.poll_seconds}s` : 'auto-poll off (manual poll)'}{s.last_poll.at && <> · last poll {fmtDateTime(s.last_poll.at)}</>}</>
              : <>Set IMAP_HOST, IMAP_USER, IMAP_PASSWORD (app password) and IMAP_ENABLED in .env to monitor a real mailbox. Until then, .eml fixtures are ingested through the identical code path and are labelled “EML_UPLOAD”.</>}</p>
          </div>
          <div className="rounded-xl border border-slate-200 bg-white p-3 text-sm">
            <p className="font-medium text-slate-900">Outbound vendor messages: <Badge tone={s.outbound_mode === 'live' ? 'red' : 'blue'}>{s.outbound_mode}</Badge></p>
            <p className="mt-1 text-xs text-slate-600">{s.outbound_mode === 'live' ? 'Messages are sent via SMTP only to allowlisted recipients after approval.' : 'Sandbox: approved messages are recorded but not sent.'}</p>
          </div>
        </div>
      )}
      {msg && <p className="mb-3 rounded-lg bg-indigo-50 px-3 py-2 text-sm text-indigo-800">{msg}</p>}
      <ErrorBox error={err} />
      {emails.loading && !emails.data ? <Spinner /> : !emails.data?.length ? <Card><Empty icon={<Mail size={22} />} title="No emails received yet" hint="Poll the mailbox, or ingest a fixture from data/emails (also available in the Demo center)." /></Card> : (
        <div className="space-y-3">
          {emails.data.map((e) => (
            <Card key={e.id} pad={false}>
              <div className="flex flex-wrap items-start justify-between gap-3 px-4 py-3">
                <div className="min-w-0">
                  <p className="flex items-center gap-2 font-medium text-slate-900">{e.is_forwarded && <CornerUpRight size={14} className="text-violet-500" />}{e.subject || '(no subject)'}</p>
                  <p className="text-xs text-slate-500">{e.from_name} &lt;{e.from_address}&gt; · {fmtDateTime(e.received_at)} · <span className="font-mono">{e.message_id}</span></p>
                  {e.body_preview && <p className="mt-1 line-clamp-2 text-xs text-slate-600">{e.body_preview}</p>}
                </div>
                <div className="flex gap-1.5"><Badge tone={e.channel === 'IMAP' ? 'green' : 'gray'}>{e.channel === 'IMAP' ? 'IMAP mailbox' : '.eml fixture'}</Badge><Badge tone={STATUS_TONE[e.status] ?? 'gray'}>{titleCase(e.status)}</Badge></div>
              </div>
              {e.attachments.length > 0 && (
                <ul className="divide-y divide-slate-100 border-t border-slate-100">
                  {e.attachments.map((a) => (
                    <li key={a.id} className="flex flex-wrap items-center justify-between gap-2 px-4 py-2 text-sm">
                      <span className="flex items-center gap-2"><Paperclip size={13} className="text-slate-400" />{a.filename}<span className="text-[11px] text-slate-400">{(a.size / 1024).toFixed(0)} KB</span>
                        {a.status !== 'ACCEPTED' && <Badge tone={a.status === 'IGNORED' ? 'gray' : 'red'}>{titleCase(a.status)}</Badge>}</span>
                      {a.invoice ? (
                        <Link to={`/invoices/${a.invoice.id}`} className="flex items-center gap-2 text-xs"><span className="text-slate-500">{a.invoice.ref}</span><DecisionBadge inv={a.invoice} /></Link>
                      ) : <span className="text-xs text-rose-600">{a.reason}</span>}
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          ))}
        </div>
      )}
    </div>
  )
}
