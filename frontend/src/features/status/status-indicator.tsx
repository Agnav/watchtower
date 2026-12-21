import { useQuery } from '@tanstack/react-query'
import { Check, CircleAlert, LoaderCircle } from 'lucide-react'

import { apiRequest } from '@/lib/api/client'

type HealthPayload = { status: string }
type ServiceCheck = 'checking' | 'available' | 'unavailable'

function useServiceCheck(path: string) {
  const query = useQuery({
    queryKey: ['service-status', path],
    queryFn: () => apiRequest<HealthPayload>(path),
    refetchInterval: 15_000,
  })

  const state: ServiceCheck = query.isPending
    ? 'checking'
    : query.isError || query.data?.status !== 'ready' && query.data?.status !== 'ok'
      ? 'unavailable'
      : 'available'

  return { state, refresh: query.refetch }
}

function StatusMark({ state }: { state: ServiceCheck }) {
  if (state === 'checking') {
    return <LoaderCircle aria-hidden="true" className="size-3.5 animate-spin" />
  }
  if (state === 'available') {
    return <Check aria-hidden="true" className="size-3.5 text-emerald-700" />
  }
  return <CircleAlert aria-hidden="true" className="size-3.5 text-rose-700" />
}

export function StatusIndicator() {
  const api = useServiceCheck('/healthz')
  const dependencies = useServiceCheck('/readyz')
  const healthy = api.state === 'available' && dependencies.state === 'available'

  return (
    <div
      aria-label={`API ${api.state}; dependencies ${dependencies.state}`}
      className="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-muted-foreground"
      role="status"
    >
      <span className="flex items-center gap-1.5">
        <StatusMark state={api.state} />
        API
      </span>
      <span className="flex items-center gap-1.5">
        <StatusMark state={dependencies.state} />
        Dependencies
      </span>
      <span
        className={`rounded-full px-2 py-0.5 font-medium ${
          healthy ? 'bg-emerald-100 text-emerald-800' : 'bg-amber-100 text-amber-900'
        }`}
      >
        {healthy ? 'Ready' : 'Check service'}
      </span>
    </div>
  )
}
