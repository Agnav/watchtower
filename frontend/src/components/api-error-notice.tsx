import { CircleAlert } from 'lucide-react'

import { ApiError, type ApiErrorDetail } from '@/lib/api/client'

export function ApiErrorNotice({ error }: { error: unknown }) {
  if (!error) return null
  const details = error instanceof ApiError ? error.details : undefined
  return (
    <div
      className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2.5 text-sm text-rose-900"
      role="alert"
    >
      <p className="flex items-start gap-2">
        <CircleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
        {error instanceof Error ? error.message : 'The request could not be completed.'}
      </p>
      {details?.map((detail: ApiErrorDetail, index) => (
        <p className="mt-1 pl-6 text-xs" key={`${detail.field ?? 'request'}-${index}`}>
          {detail.field ? `${detail.field}: ` : ''}
          {detail.message}
        </p>
      ))}
    </div>
  )
}
