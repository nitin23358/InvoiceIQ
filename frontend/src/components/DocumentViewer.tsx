import { useState } from 'react'
import { ExternalLink, ZoomIn, ZoomOut } from 'lucide-react'
import { withToken } from '../api'
import { cx } from './ui'

export type Highlight = { key: string; page: number; bbox: number[]; label: string; tone?: 'indigo' | 'amber' | 'red' | 'green' }

const TONE = {
  indigo: 'border-indigo-500 bg-indigo-400/15',
  amber: 'border-amber-500 bg-amber-400/20',
  red: 'border-rose-500 bg-rose-400/20',
  green: 'border-emerald-500 bg-emerald-400/15',
}

export function DocumentViewer({ invoiceId, pageCount, highlights, active, rotated }: {
  invoiceId: number; pageCount: number; highlights: Highlight[]; active?: string | null; rotated?: number[]
}) {
  const [zoom, setZoom] = useState(1)
  const pages = Array.from({ length: Math.max(1, pageCount || 1) }, (_, i) => i + 1)
  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center justify-between border-b border-slate-200 bg-white px-3 py-2 text-xs text-slate-500">
        <span>{pages.length} page(s) · hover a field to see where it was read</span>
        <div className="flex items-center gap-1">
          <button className="rounded p-1 hover:bg-slate-100" onClick={() => setZoom((z) => Math.max(0.6, z - 0.2))} aria-label="Zoom out"><ZoomOut size={14} /></button>
          <span className="w-10 text-center num">{Math.round(zoom * 100)}%</span>
          <button className="rounded p-1 hover:bg-slate-100" onClick={() => setZoom((z) => Math.min(2, z + 0.2))} aria-label="Zoom in"><ZoomIn size={14} /></button>
          <a className="ml-2 inline-flex items-center gap-1 rounded px-2 py-1 font-medium text-indigo-600 hover:bg-indigo-50" target="_blank" rel="noreferrer"
            href={withToken(`/api/invoices/${invoiceId}/document`)}><ExternalLink size={12} /> Original</a>
        </div>
      </div>
      <div className="flex-1 overflow-auto bg-slate-100 p-3">
        {pages.map((p) => {
          const hl = highlights.filter((h) => h.page === p && h.bbox?.length === 4 && !(rotated ?? []).includes(p))
          return (
            <div key={p} className="relative mx-auto mb-3 bg-white shadow" style={{ width: `${zoom * 100}%` }}>
              <img src={withToken(`/api/invoices/${invoiceId}/pages/${p}.png`)} alt={`Invoice page ${p}`} className="block w-full" loading="lazy" />
              {hl.map((h) => {
                const [x0, y0, x1, y1] = h.bbox
                const on = active === h.key
                return (
                  <div key={h.key + p} title={h.label}
                    className={cx('pointer-events-none absolute rounded-sm border-2 transition-all', TONE[h.tone ?? 'indigo'], on ? 'opacity-100' : 'opacity-0')}
                    style={{ left: `${x0 * 100 - 0.4}%`, top: `${y0 * 100 - 0.3}%`, width: `${(x1 - x0) * 100 + 0.8}%`, height: `${(y1 - y0) * 100 + 0.6}%` }}>
                    {on && <span className="absolute -top-5 left-0 whitespace-nowrap rounded bg-slate-900 px-1.5 py-0.5 text-[10px] text-white">{h.label}</span>}
                  </div>
                )
              })}
              <span className="absolute bottom-1 right-2 text-[10px] text-slate-400">page {p}</span>
            </div>
          )
        })}
      </div>
    </div>
  )
}
