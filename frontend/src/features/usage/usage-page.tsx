import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { CircleDollarSign } from 'lucide-react'

import type { ConsolePage } from '@/components/app-shell'
import { ApiErrorNotice } from '@/components/api-error-notice'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { apiRequest } from '@/lib/api/client'

type UsageItem = {
  period: string
  provider_cost_micros: number
  run_count: number
}
type UsageResponse = {
  group_by: 'day' | 'model'
  unresolved_estimated_exposure_micros: number
  items: UsageItem[]
}

function formatMicros(value: number) {
  const sign = value < 0 ? '−' : ''
  const absolute = Math.abs(value)
  return `${sign}$${Math.floor(absolute / 1_000_000)}.${String(absolute % 1_000_000).padStart(6, '0')}`
}

export function UsagePage({ navigate }: { navigate: (page: ConsolePage) => void }) {
  const [groupBy, setGroupBy] = useState<'day' | 'model'>('day')
  const usageQuery = useQuery({
    queryKey: ['usage', groupBy],
    queryFn: ({ signal }) =>
      apiRequest<UsageResponse>(`/v1/usage?group_by=${groupBy}`, { signal }),
  })

  return (
    <section>
      <p className="mb-2 text-sm font-medium text-blue-800">Project usage</p>
      <h1 className="text-3xl font-semibold tracking-tight text-slate-950">Usage</h1>
      <p className="mt-2 max-w-2xl text-sm leading-relaxed text-slate-600">
        Review provider spend for this project. Watchtower credit balances and internal ledger
        operations are not exposed in the console.
      </p>
      {usageQuery.isError && <ApiErrorNotice error={usageQuery.error} />}
      {!usageQuery.data && usageQuery.isPending && (
        <p className="mt-8 text-sm text-slate-500">Loading project usage…</p>
      )}
      {usageQuery.data && (
        <div className="mt-7 space-y-5">
          <Card>
            <CardHeader className="flex-row items-end justify-between gap-4">
              <div>
                <CardTitle className="flex items-center gap-2 text-base">
                  <CircleDollarSign aria-hidden="true" className="size-4 text-blue-700" />
                  Provider usage
                </CardTitle>
                <CardDescription className="mt-1">
                  BYOK provider cost and unresolved exposure for the selected project.
                </CardDescription>
              </div>
              <label className="space-y-1 text-xs text-slate-600">
                <span className="sr-only">Group usage by</span>
                <select
                  className="h-9 rounded-md border border-input bg-background px-3 text-sm"
                  onChange={(event) => setGroupBy(event.target.value as 'day' | 'model')}
                  value={groupBy}
                >
                  <option value="day">Group by day</option>
                  <option value="model">Group by model</option>
                </select>
              </label>
            </CardHeader>
            <CardContent>
              {usageQuery.data.items.length === 0 ? (
                <p className="rounded-lg border border-dashed border-slate-300 p-6 text-center text-sm text-slate-500">
                  No confirmed provider usage in this period.
                </p>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[480px] border-collapse text-left text-sm">
                    <thead>
                      <tr className="border-b border-slate-200 text-xs text-slate-500">
                        <th className="px-3 py-2 font-medium">{groupBy === 'day' ? 'UTC day' : 'Model'}</th>
                        <th className="px-3 py-2 text-right font-medium">Provider cost</th>
                        <th className="px-3 py-2 text-right font-medium">Runs</th>
                      </tr>
                    </thead>
                    <tbody>
                      {usageQuery.data.items.map((item) => (
                        <tr className="border-b border-slate-100" key={item.period}>
                          <td className="px-3 py-3">{item.period}</td>
                          <td className="px-3 py-3 text-right tabular-nums">{formatMicros(item.provider_cost_micros)}</td>
                          <td className="px-3 py-3 text-right tabular-nums">{item.run_count}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </CardContent>
          </Card>
          <Card>
            <CardHeader>
              <CardTitle className="text-base">Unresolved provider exposure</CardTitle>
              <CardDescription>Estimated cost for calls where provider usage is not yet confirmed.</CardDescription>
            </CardHeader>
            <CardContent className="text-2xl font-semibold tabular-nums">
              {formatMicros(usageQuery.data.unresolved_estimated_exposure_micros)}
            </CardContent>
          </Card>
        </div>
      )}
      <button className="mt-4 text-sm text-blue-700 hover:underline" onClick={() => navigate('access')} type="button">
        Manage organization credentials
      </button>
    </section>
  )
}
