// Thin API client. The JWT is kept in sessionStorage (cleared when the tab closes).
export type User = { id: number; email: string; name: string; role: string; permissions: string[] }

const TOKEN_KEY = 'invoiceiq.token'
export const getToken = () => sessionStorage.getItem(TOKEN_KEY)
export const setToken = (t: string | null) => (t ? sessionStorage.setItem(TOKEN_KEY, t) : sessionStorage.removeItem(TOKEN_KEY))

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

async function request<T>(method: string, path: string, body?: unknown, isForm = false): Promise<T> {
  const headers: Record<string, string> = {}
  const token = getToken()
  if (token) headers.Authorization = `Bearer ${token}`
  if (body !== undefined && !isForm) headers['Content-Type'] = 'application/json'
  const res = await fetch(path, {
    method,
    headers,
    body: body === undefined ? undefined : isForm ? (body as FormData) : JSON.stringify(body),
  })
  if (res.status === 401 && path !== '/api/auth/login') {
    setToken(null)
    window.dispatchEvent(new Event('invoiceiq:logout'))
  }
  const text = await res.text()
  const data = text ? safeJson(text) : null
  if (!res.ok) {
    const d = data as { detail?: unknown } | null
    let msg = res.statusText
    if (d && typeof d.detail === 'string') msg = d.detail
    else if (d && Array.isArray(d.detail)) msg = d.detail.map((x: { msg?: string }) => x.msg).join('; ')
    throw new ApiError(res.status, msg)
  }
  return data as T
}

function safeJson(t: string) {
  try {
    return JSON.parse(t)
  } catch {
    return t
  }
}

export const api = {
  get: <T,>(p: string) => request<T>('GET', p),
  post: <T,>(p: string, b?: unknown) => request<T>('POST', p, b ?? {}),
  patch: <T,>(p: string, b: unknown) => request<T>('PATCH', p, b),
  upload: <T,>(p: string, form: FormData) => request<T>('POST', p, form, true),
}

export const withToken = (url: string) => `${url}${url.includes('?') ? '&' : '?'}token=${encodeURIComponent(getToken() ?? '')}`

// ------------------------------------------------------------------ shared types
export type InvoiceRow = {
  id: number; ref: string; source: string; filename: string | null; processing_status: string
  decision: string | null; final_decision: string | null; effective_decision: string | null; review_status: string
  doc_type: string | null; vendor_id: number | null; vendor_name: string | null; vendor_known: boolean
  invoice_number: string | null; invoice_date: string | null; currency: string | null; total_amount: string | null
  po_number: string | null; po_match_method: string | null; decision_summary: string | null
  extraction_quality: number | null; ocr_used: boolean; processing_ms: number | null; latest_run_id: number | null
  created_at: string; decided_at: string | null
}

export type WorkflowEvent = {
  id: number; seq: number; stage: string; status: string; message: string | null
  data: Record<string, unknown> | null; level: string; duration_ms: number | null; created_at: string
}

export type Run = {
  id: number; invoice_id: number; trigger: string; status: string; current_stage: string | null; attempt: number
  correlation_id: string; error: string | null; rule_version: number | null; decision: string | null
  requested_by: string | null; created_at: string; started_at: string | null; finished_at: string | null
}

export type RuleRow = {
  code: string; name: string; stage: string; severity: string; outcome: string; message: string
  expected: string | null; actual: string | null; discrepancy: string | null; evidence: Record<string, unknown> | null
}
