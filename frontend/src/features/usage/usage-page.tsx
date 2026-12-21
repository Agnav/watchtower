import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { CircleDollarSign, KeyRound, RotateCw } from 'lucide-react'

import type { ConsolePage } from '@/components/app-shell'
import { ApiErrorNotice } from '@/components/api-error-notice'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { apiRequest } from '@/lib/api/client'
import { useConnectionStore } from '@/stores/connection-store'

type UsageItem = {
  period: string
  provider_cost_micros: number
  markup_micros: number
  fee_micros: number
  billed_micros: number
  run_count: number
}

type UsageResponse = {
  group_by: 'day' | 'model'
  balance_micros: number
  monthly_budget_micros: number | null
  unresolved_estimated_exposure_micros: number
  items: UsageItem[]
}

type ModelPrice = {
  provider: string
  model: string
  tier: string
  priority: number
  input_micros_per_1k: number
  output_micros_per_1k: number
}

function formatMicros(value: number) {
  const sign = value < 0 ? '−' : ''
  const absolute = Math.abs(value)
  const whole = Math.floor(absolute / 1_000_000)
  const fraction = String(absolute % 1_000_000).padStart(6, '0')
  return `${sign}$${whole}.${fraction}`
}

export function UsagePage({ navigate }: { navigate: (page: ConsolePage) => void }) {
  const tenantApiKey = useConnectionStore((state) => state.tenantApiKey)
  const [groupBy, setGroupBy] = useState<'day' | 'model'>('day')
  const usageQuery = useQuery({
    queryKey: ['tenant', 'usage', groupBy],
    queryFn: ({ signal }) =>
      apiRequest<UsageResponse>(
        `/v1/usage?group_by=${groupBy}`,
        { signal },
        tenantApiKey ?? undefined,
      ),
    enabled: tenantApiKey !== null,
  })
  const pricesQuery = useQuery({
    queryKey: ['tenant', 'model-prices'],
    queryFn: ({ signal }) =>
      apiRequest<ModelPrice[]>('/v1/model-prices', { signal }, tenantApiKey ?? undefined),
    enabled: tenantApiKey !== null,
  })

  return (
    <section>
      <p className="mb-2 text-sm font-medium text-blue-800">Billing and cost visibility</p>
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-3xl font-semibold tracking-tight text-slate-950">Usage</h1>
          <p className="mt-2 max-w-2xl text-sm leading-relaxed text-slate-600">
            Review confirmed model spend, platform fees, and estimated exposure from calls with
            unknown outcomes.
          </p>
        </div>
        {tenantApiKey && (
          <Button
            disabled={usageQuery.isFetching}
            onClick={() => {
              void usageQuery.refetch()
              void pricesQuery.refetch()
            }}
            variant="outline"
          >
            <RotateCw
              aria-hidden="true"
              className={`size-4 ${usageQuery.isFetching ? 'animate-spin' : ''}`}
            />
            Refresh
          </Button>
        )}
      </div>

      {!tenantApiKey ? (
        <Card className="mt-7 max-w-xl">
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base">
              <KeyRound aria-hidden="true" className="size-4 text-blue-700" />
              Connect a tenant to view usage
            </CardTitle>
            <CardDescription>Billing data and model prices are tenant-scoped.</CardDescription>
          </CardHeader>
          <CardContent>
            <Button onClick={() => navigate('access')} variant="outline">
              Open tenant access
            </Button>
          </CardContent>
        </Card>
      ) : (
        <div className="mt-7 space-y-5">
          {usageQuery.isError && <ApiErrorNotice error={usageQuery.error} />}
          {usageQuery.data && (
            <>
              <div className="grid gap-4 sm:grid-cols-3">
                <Card>
                  <CardHeader className="pb-2">
                    <CardDescription>Available credits</CardDescription>
                    <CardTitle className="text-2xl tabular-nums">
                      {formatMicros(usageQuery.data.balance_micros)}
                    </CardTitle>
                  </CardHeader>
                  <CardContent className="text-xs text-slate-500">
                    Credit balance after reservations and settlements
                  </CardContent>
                </Card>
                <Card>
                  <CardHeader className="pb-2">
                    <CardDescription>Monthly budget</CardDescription>
                    <CardTitle className="text-2xl tabular-nums">
                      {usageQuery.data.monthly_budget_micros === null
                        ? 'No cap'
                        : formatMicros(usageQuery.data.monthly_budget_micros)}
                    </CardTitle>
                  </CardHeader>
                  <CardContent className="text-xs text-slate-500">
                    {usageQuery.data.monthly_budget_micros === null
                      ? 'No tenant-wide monthly limit is configured'
                      : 'Configured by your Watchtower administrator'}
                  </CardContent>
                </Card>
                <Card>
                  <CardHeader className="pb-2">
                    <CardDescription>Unresolved estimated exposure</CardDescription>
                    <CardTitle className="text-2xl tabular-nums">
                      {formatMicros(usageQuery.data.unresolved_estimated_exposure_micros)}
                    </CardTitle>
                  </CardHeader>
                  <CardContent className="text-xs text-slate-500">
                    Reserved budget for calls without confirmed provider usage
                  </CardContent>
                </Card>
              </div>

              <Card>
                <CardHeader className="flex-row items-end justify-between gap-4">
                  <div>
                    <CardTitle className="flex items-center gap-2 text-base">
                      <CircleDollarSign
                        aria-hidden="true"
                        className="size-4 text-blue-700"
                      />
                      Confirmed usage
                    </CardTitle>
                    <CardDescription className="mt-1">
                      Provider cost, markup, platform fees, and charged credits.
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
                  {usageQuery.isPending ? (
                    <p className="py-8 text-center text-sm text-slate-500">Loading usage…</p>
                  ) : usageQuery.data.items.length === 0 ? (
                    <p className="rounded-lg border border-dashed border-slate-300 p-6 text-center text-sm text-slate-500">
                      No confirmed model usage in the current month.
                    </p>
                  ) : (
                    <div className="overflow-x-auto">
                      <table className="w-full min-w-[680px] border-collapse text-left text-sm">
                        <thead>
                          <tr className="border-b border-slate-200 text-xs text-slate-500">
                            <th className="px-3 py-2 font-medium">
                              {groupBy === 'day' ? 'UTC day' : 'Model'}
                            </th>
                            <th className="px-3 py-2 text-right font-medium">Provider cost</th>
                            <th className="px-3 py-2 text-right font-medium">Markup</th>
                            <th className="px-3 py-2 text-right font-medium">Fees</th>
                            <th className="px-3 py-2 text-right font-medium">Credits charged</th>
                            <th className="px-3 py-2 text-right font-medium">Runs</th>
                          </tr>
                        </thead>
                        <tbody>
                          {usageQuery.data.items.map((item) => (
                            <tr className="border-b border-slate-100 last:border-0" key={item.period}>
                              <td className="px-3 py-3 font-mono text-xs text-slate-700">
                                {item.period}
                              </td>
                              <td className="px-3 py-3 text-right tabular-nums">
                                {formatMicros(item.provider_cost_micros)}
                              </td>
                              <td className="px-3 py-3 text-right tabular-nums">
                                {formatMicros(item.markup_micros)}
                              </td>
                              <td className="px-3 py-3 text-right tabular-nums">
                                {formatMicros(item.fee_micros)}
                              </td>
                              <td className="px-3 py-3 text-right font-medium tabular-nums">
                                {formatMicros(item.billed_micros)}
                              </td>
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
                  <CardTitle className="text-base">Configured model prices</CardTitle>
                  <CardDescription>
                    Rates are in integer micro-dollars per 1,000 tokens. Changes apply to new
                    attempts only.
                  </CardDescription>
                </CardHeader>
                <CardContent>
                  {pricesQuery.isError && <ApiErrorNotice error={pricesQuery.error} />}
                  {pricesQuery.data?.length === 0 && (
                    <p className="rounded-lg border border-dashed border-slate-300 p-4 text-sm text-slate-500">
                      No enabled model prices are configured. Ask your administrator to configure
                      prices before submitting a run.
                    </p>
                  )}
                  {pricesQuery.data && pricesQuery.data.length > 0 && (
                    <div className="overflow-x-auto">
                      <table className="w-full min-w-[480px] border-collapse text-left text-sm">
                        <thead>
                          <tr className="border-b border-slate-200 text-xs text-slate-500">
                            <th className="px-3 py-2 font-medium">Model</th>
                            <th className="px-3 py-2 font-medium">Tier</th>
                            <th className="px-3 py-2 text-right font-medium">Input / 1K</th>
                            <th className="px-3 py-2 text-right font-medium">Output / 1K</th>
                          </tr>
                        </thead>
                        <tbody>
                          {pricesQuery.data.map((price) => (
                            <tr
                              className="border-b border-slate-100 last:border-0"
                              key={`${price.provider}:${price.model}`}
                            >
                              <td className="px-3 py-3 font-mono text-xs">
                                {price.provider} / {price.model}
                              </td>
                              <td className="px-3 py-3 text-xs text-slate-600">{price.tier}</td>
                              <td className="px-3 py-3 text-right tabular-nums">
                                {formatMicros(price.input_micros_per_1k)}
                              </td>
                              <td className="px-3 py-3 text-right tabular-nums">
                                {formatMicros(price.output_micros_per_1k)}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </CardContent>
              </Card>
            </>
          )}
        </div>
      )}
    </section>
  )
}
