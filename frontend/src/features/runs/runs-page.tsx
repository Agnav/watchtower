import { useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertCircle,
  Ban,
  Check,
  CircleDashed,
  Clock3,
  KeyRound,
  LoaderCircle,
  Play,
  RotateCw,
  Terminal,
} from 'lucide-react'

import { ApiErrorNotice } from '@/components/api-error-notice'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { apiRequest } from '@/lib/api/client'
import { useConnectionStore } from '@/stores/connection-store'
import type { ConsolePage } from '@/components/app-shell'

type InputMode = 'text' | 'json' | 'messages'

type RegisteredTool = {
  id: string
  name: string
  description: string
}

type RunAccepted = {
  run_id: string
  status: string
}

type RunStatus = {
  run_id: string
  status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled' | string
  result: unknown
  error: Record<string, unknown> | null
}

type RunListItem = {
  run_id: string
  status: string
  agent: string | null
  agent_version: number | null
  created_at: string
}

type RunListResponse = {
  items: RunListItem[]
  next_cursor: string | null
}

type RunStep = {
  step_index: number
  type: string
  status: string
  attempt: number
  started_at: string | null
  finished_at: string | null
  error_code: string | null
  error_message: string | null
}

type AgentSummary = {
  name: string
  latest_version: number
}

type RunRequest = {
  agent?: string
  input?: unknown
  messages?: Array<Record<string, unknown>>
  tools?: string[]
  model_policy?: Record<string, string | number>
  limits?: Record<string, number>
  key_source?: 'platform' | 'tenant'
  webhook_url?: string
}

const defaultMessages = JSON.stringify(
  [{ role: 'user', content: 'Say hello in one sentence.' }],
  null,
  2,
)

function terminal(status: string | undefined) {
  return status === 'succeeded' || status === 'failed' || status === 'cancelled'
}

function StatusIcon({ status }: { status: string }) {
  if (status === 'succeeded') {
    return <Check aria-hidden="true" className="size-4 text-emerald-700" />
  }
  if (status === 'failed') {
    return <AlertCircle aria-hidden="true" className="size-4 text-rose-700" />
  }
  if (status === 'cancelled') {
    return <Ban aria-hidden="true" className="size-4 text-slate-500" />
  }
  if (status === 'running') {
    return <LoaderCircle aria-hidden="true" className="size-4 animate-spin text-blue-700" />
  }
  return <CircleDashed aria-hidden="true" className="size-4 text-slate-500" />
}

function ResultValue({ value }: { value: unknown }) {
  if (typeof value === 'string') {
    return <p className="whitespace-pre-wrap text-sm leading-relaxed text-slate-800">{value}</p>
  }
  return (
    <pre className="max-h-[420px] overflow-auto whitespace-pre-wrap break-words rounded-lg bg-slate-50 p-4 font-mono text-xs leading-relaxed text-slate-800">
      {JSON.stringify(value, null, 2)}
    </pre>
  )
}

export function RunsPage({ navigate }: { navigate: (page: ConsolePage) => void }) {
  const queryClient = useQueryClient()
  const tenantApiKey = useConnectionStore((state) => state.tenantApiKey)
  const connectionId = useConnectionStore((state) => state.connectionId)
  const [inputMode, setInputMode] = useState<InputMode>('text')
  const [textInput, setTextInput] = useState('')
  const [structuredInput, setStructuredInput] = useState(defaultMessages)
  const [selectedTools, setSelectedTools] = useState<string[]>([])
  const [selectedToolsOwnerKey, setSelectedToolsOwnerKey] = useState<string | null>(null)
  const [model, setModel] = useState('fake')
  const [maxOutputTokens, setMaxOutputTokens] = useState('1024')
  const [maxDuration, setMaxDuration] = useState('120')
  const [keySource, setKeySource] = useState<'platform' | 'tenant'>('platform')
  const [selectedAgent, setSelectedAgent] = useState('__adhoc__')
  const [idempotencyKey, setIdempotencyKey] = useState('')
  const [webhookUrl, setWebhookUrl] = useState('')
  const [activeRunId, setActiveRunId] = useState<string | null>(null)
  const [activeRunConnectionId, setActiveRunConnectionId] = useState<string | null>(null)
  const [inputError, setInputError] = useState<string | null>(null)
  const [historyStatus, setHistoryStatus] = useState('')
  const [historyAgent, setHistoryAgent] = useState('')
  const [historyCursor, setHistoryCursor] = useState<string | null>(null)
  const [cancelRequestedRunId, setCancelRequestedRunId] = useState<string | null>(null)
  const visibleRunId = activeRunConnectionId === connectionId ? activeRunId : null
  const toolsForCurrentTenant =
    selectedToolsOwnerKey === connectionId ? selectedTools : []

  const toolsQuery = useQuery({
    queryKey: ['tenant', 'tools'],
    queryFn: ({ signal }) =>
      apiRequest<RegisteredTool[]>('/v1/tools', { signal }, tenantApiKey ?? undefined),
    enabled: tenantApiKey !== null,
  })
  const agentsQuery = useQuery({
    queryKey: ['tenant', 'agents'],
    queryFn: ({ signal }) =>
      apiRequest<AgentSummary[]>('/v1/agents', { signal }, tenantApiKey ?? undefined),
    enabled: tenantApiKey !== null,
  })

  const runQuery = useQuery({
    queryKey: ['tenant', 'run', visibleRunId],
    queryFn: ({ signal }) =>
      apiRequest<RunStatus>(
        `/v1/runs/${encodeURIComponent(visibleRunId ?? '')}`,
        { signal },
        tenantApiKey ?? undefined,
      ),
    enabled: visibleRunId !== null && tenantApiKey !== null,
    refetchInterval: (query) =>
      query.state.status === 'error' || terminal(query.state.data?.status) ? false : 1_500,
    refetchIntervalInBackground: true,
  })
  const stepsQuery = useQuery({
    queryKey: ['tenant', 'run-steps', visibleRunId],
    queryFn: ({ signal }) =>
      apiRequest<RunStep[]>(
        `/v1/runs/${encodeURIComponent(visibleRunId ?? '')}/steps`,
        { signal },
        tenantApiKey ?? undefined,
      ),
    enabled: visibleRunId !== null && tenantApiKey !== null,
    refetchInterval: terminal(runQuery.data?.status) ? false : 1_500,
  })
  const historyQuery = useQuery({
    queryKey: ['tenant', 'runs', historyStatus, historyAgent, historyCursor],
    queryFn: ({ signal }) => {
      const params = new URLSearchParams({ limit: '20' })
      if (historyStatus) params.set('status', historyStatus)
      if (historyAgent) params.set('agent', historyAgent)
      if (historyCursor) params.set('cursor', historyCursor)
      return apiRequest<RunListResponse>(
        `/v1/runs?${params.toString()}`,
        { signal },
        tenantApiKey ?? undefined,
      )
    },
    enabled: tenantApiKey !== null,
  })

  const submitMutation = useMutation({
    mutationFn: (body: RunRequest) =>
      apiRequest<RunAccepted>(
        '/v1/runs',
        {
          method: 'POST',
          headers: idempotencyKey.trim()
            ? { 'Idempotency-Key': idempotencyKey.trim() }
            : undefined,
          body: JSON.stringify(body),
        },
        tenantApiKey ?? undefined,
      ),
  })
  const cancelMutation = useMutation({
    mutationFn: (runId: string) =>
      apiRequest<{ run_id: string; status: string; cancel_requested: boolean }>(
        `/v1/runs/${encodeURIComponent(runId)}/cancel`,
        { method: 'POST' },
        tenantApiKey ?? undefined,
      ),
    onSuccess: async (result) => {
      setCancelRequestedRunId(result.cancel_requested ? result.run_id : null)
      await queryClient.invalidateQueries({ queryKey: ['tenant', 'run', result.run_id] })
      await queryClient.invalidateQueries({ queryKey: ['tenant', 'runs'] })
    },
  })

  function toggleTool(name: string) {
    const currentTools = toolsForCurrentTenant
    setSelectedToolsOwnerKey(connectionId)
    setSelectedTools(
      currentTools.includes(name)
        ? currentTools.filter((toolName) => toolName !== name)
        : [...currentTools, name],
    )
  }

  function buildRequest(): RunRequest | null {
    setInputError(null)
    if (selectedAgent !== '__adhoc__') {
      if (!textInput.trim()) {
        setInputError('Enter a prompt before submitting.')
        return null
      }
      return {
        agent: selectedAgent,
        input: textInput,
        ...(webhookUrl.trim() ? { webhook_url: webhookUrl.trim() } : {}),
      }
    }

    let input: unknown
    let messages: Array<Record<string, unknown>> | undefined

    if (inputMode === 'text') {
      if (!textInput.trim()) {
        setInputError('Enter a prompt before submitting.')
        return null
      }
      input = textInput
    } else {
      let parsed: unknown
      try {
        parsed = JSON.parse(structuredInput)
      } catch {
        setInputError('The input must be valid JSON.')
        return null
      }
      if (inputMode === 'json') {
        if (parsed === null) {
          setInputError('JSON null is not accepted as a run input.')
          return null
        }
        input = parsed
      } else if (
        !Array.isArray(parsed) ||
        parsed.length === 0 ||
        parsed.some((message) => message === null || Array.isArray(message) || typeof message !== 'object')
      ) {
        setInputError('Messages must be a non-empty JSON array of objects.')
        return null
      } else {
        messages = parsed as Array<Record<string, unknown>>
      }
    }

    const outputTokens = Number(maxOutputTokens)
    const duration = Number(maxDuration)
    if (!Number.isInteger(outputTokens) || outputTokens < 1 || outputTokens > 32_768) {
      setInputError('Maximum output tokens must be a whole number from 1 to 32768.')
      return null
    }
    if (!Number.isInteger(duration) || duration < 1 || duration > 86_400) {
      setInputError('Maximum duration must be a whole number from 1 to 86400 seconds.')
      return null
    }

    return {
      ...(inputMode === 'messages' ? { messages } : { input }),
      tools: toolsForCurrentTenant.filter((name) =>
        toolsQuery.data?.some((registeredTool) => registeredTool.name === name),
      ),
      model_policy: { model: model.trim() || 'fake', max_output_tokens: outputTokens },
      limits: { max_duration_s: duration },
      key_source: keySource,
      ...(webhookUrl.trim() ? { webhook_url: webhookUrl.trim() } : {}),
    }
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!tenantApiKey) return
    const body = buildRequest()
    if (!body) return

    try {
      const accepted = await submitMutation.mutateAsync(body)
      submitMutation.reset()
      setActiveRunId(accepted.run_id)
      setActiveRunConnectionId(connectionId)
      setCancelRequestedRunId(null)
      setHistoryCursor(null)
      await queryClient.invalidateQueries({ queryKey: ['tenant', 'runs'] })
    } catch {
      // The mutation's error is rendered inline, and the user's form remains intact.
    }
  }

  return (
    <section>
      <p className="mb-2 text-sm font-medium text-blue-800">Execution workspace</p>
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-3xl font-semibold tracking-tight text-slate-950">Run a workflow</h1>
          <p className="mt-2 max-w-2xl text-sm leading-relaxed text-slate-600">
            Submit model input, allow tenant tools, then follow the durable run to its final result.
          </p>
        </div>
        {visibleRunId && (
          <span className="flex items-center gap-2 rounded-full border border-slate-200 bg-white px-3 py-1.5 text-xs text-slate-600">
            <Clock3 aria-hidden="true" className="size-3.5" />
            Run status refreshes every 1.5 seconds
          </span>
        )}
      </div>

      {!tenantApiKey ? (
        <Card className="mt-7 max-w-xl">
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base">
              <KeyRound aria-hidden="true" className="size-4 text-blue-700" />
              Connect a tenant to submit runs
            </CardTitle>
            <CardDescription>Run data and tool access are tenant-scoped.</CardDescription>
          </CardHeader>
          <CardContent>
            <Button onClick={() => navigate('access')} variant="outline">
              Open tenant access
            </Button>
          </CardContent>
        </Card>
      ) : (
        <div className="mt-7 grid items-start gap-5 xl:grid-cols-[minmax(0,1.1fr)_minmax(370px,0.9fr)]">
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-base">
                <Terminal aria-hidden="true" className="size-4 text-blue-700" />
                Request
              </CardTitle>
              <CardDescription>
                Text is the quickest path. JSON and messages match the API’s structured inputs.
              </CardDescription>
            </CardHeader>
            <CardContent>
              <form className="space-y-5" onSubmit={handleSubmit}>
                <div className="space-y-1.5">
                  <Label htmlFor="run-agent">Configuration</Label>
                  <select
                    className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
                    id="run-agent"
                    onChange={(event) => {
                      setSelectedAgent(event.target.value)
                      if (event.target.value !== '__adhoc__') setInputMode('text')
                    }}
                    value={selectedAgent}
                  >
                    <option value="__adhoc__">Ad hoc run</option>
                    {agentsQuery.data?.map((agent) => (
                      <option key={agent.name} value={agent.name}>
                        {agent.name} · latest v{agent.latest_version}
                      </option>
                    ))}
                  </select>
                  {selectedAgent !== '__adhoc__' && (
                    <p className="text-xs text-slate-500">
                      This run uses the latest published version. Its prompt, tools, and limits
                      cannot be overridden here.
                    </p>
                  )}
                </div>
                {selectedAgent === '__adhoc__' && (
                  <fieldset className="space-y-2">
                    <legend className="text-sm font-medium text-slate-900">Input format</legend>
                    <div className="grid grid-cols-3 gap-2">
                      {(['text', 'json', 'messages'] as const).map((mode) => (
                        <button
                          aria-pressed={inputMode === mode}
                          className={`rounded-md border px-3 py-2 text-sm capitalize transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-700 ${
                            inputMode === mode
                              ? 'border-blue-300 bg-blue-50 font-medium text-blue-900'
                              : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50'
                          }`}
                          key={mode}
                          onClick={() => setInputMode(mode)}
                          type="button"
                        >
                          {mode}
                        </button>
                      ))}
                    </div>
                  </fieldset>
                )}

                {inputMode === 'text' ? (
                  <div className="space-y-1.5">
                    <Label htmlFor="run-input">Prompt</Label>
                    <Textarea
                      className="min-h-36"
                      id="run-input"
                      onChange={(event) => setTextInput(event.target.value)}
                      placeholder="Ask the model to do something…"
                      value={textInput}
                    />
                  </div>
                ) : (
                  <div className="space-y-1.5">
                    <Label htmlFor="run-structured">
                      {inputMode === 'json' ? 'JSON input' : 'Messages array'}
                    </Label>
                    <Textarea
                      className="min-h-44 font-mono text-xs leading-relaxed"
                      id="run-structured"
                      onChange={(event) => setStructuredInput(event.target.value)}
                      spellCheck={false}
                      value={structuredInput}
                    />
                  </div>
                )}

                {selectedAgent === '__adhoc__' && (
                  <fieldset className="space-y-2">
                    <legend className="text-sm font-medium text-slate-900">Allowed tools</legend>
                    <p className="text-xs leading-relaxed text-slate-500">
                      Tool calls execute in order. The M1 Fake provider returns scripted text and
                      does not invoke tools from this console by itself.
                    </p>
                    {toolsQuery.isPending ? (
                      <p className="text-xs text-slate-500">Loading tenant tools…</p>
                    ) : toolsQuery.isError ? (
                      <ApiErrorNotice error={toolsQuery.error} />
                    ) : toolsQuery.data?.length ? (
                      <div className="grid gap-2 sm:grid-cols-2">
                        {toolsQuery.data.map((tool) => (
                          <label
                            className="flex cursor-pointer items-start gap-2.5 rounded-lg border border-slate-200 bg-white p-3 hover:border-slate-300"
                            key={tool.id}
                          >
                            <input
                              checked={toolsForCurrentTenant.includes(tool.name)}
                              className="mt-0.5 accent-blue-700"
                              onChange={() => toggleTool(tool.name)}
                              type="checkbox"
                            />
                            <span className="min-w-0">
                              <span className="block font-mono text-xs font-medium text-slate-900">
                                {tool.name}
                              </span>
                              <span className="mt-0.5 block text-xs leading-relaxed text-slate-500">
                                {tool.description}
                              </span>
                            </span>
                          </label>
                        ))}
                      </div>
                    ) : (
                      <p className="rounded-lg border border-dashed border-slate-300 px-3 py-3 text-xs text-slate-500">
                        No tenant tools registered. You can still run the Fake provider without tools.
                        <button
                          className="ml-1 font-medium text-blue-800 underline underline-offset-2"
                          onClick={() => navigate('tools')}
                          type="button"
                        >
                          Register a tool
                        </button>
                      </p>
                    )}
                  </fieldset>
                )}

                {selectedAgent === '__adhoc__' && (
                  <details className="group rounded-lg border border-slate-200">
                    <summary className="cursor-pointer px-3 py-2.5 text-sm font-medium text-slate-800">
                      Advanced run options
                    </summary>
                    <div className="grid gap-4 border-t border-slate-200 p-3 sm:grid-cols-2">
                      <div className="space-y-1.5">
                        <Label htmlFor="run-model">Model</Label>
                        <Input
                          id="run-model"
                          onChange={(event) => setModel(event.target.value)}
                          value={model}
                        />
                      </div>
                      <div className="space-y-1.5">
                        <Label htmlFor="run-max-tokens">Max output tokens</Label>
                        <Input
                          id="run-max-tokens"
                          max="32768"
                          min="1"
                          onChange={(event) => setMaxOutputTokens(event.target.value)}
                          type="number"
                          value={maxOutputTokens}
                        />
                      </div>
                      <div className="space-y-1.5">
                        <Label htmlFor="run-duration">Max duration (seconds)</Label>
                        <Input
                          id="run-duration"
                          max="86400"
                          min="1"
                          onChange={(event) => setMaxDuration(event.target.value)}
                          type="number"
                          value={maxDuration}
                        />
                      </div>
                      <div className="space-y-1.5">
                        <Label htmlFor="run-key-source">Key source</Label>
                        <select
                          className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
                          id="run-key-source"
                          onChange={(event) =>
                            setKeySource(event.target.value as 'platform' | 'tenant')
                          }
                          value={keySource}
                        >
                          <option value="platform">Platform</option>
                          <option value="tenant">Tenant</option>
                        </select>
                      </div>
                    </div>
                  </details>
                )}

                <div className="space-y-1.5">
                  <Label htmlFor="run-idempotency">Idempotency key (optional)</Label>
                  <Input
                    id="run-idempotency"
                    maxLength={255}
                    onChange={(event) => setIdempotencyKey(event.target.value)}
                    placeholder="Leave empty to let the API generate one"
                    value={idempotencyKey}
                  />
                  <p className="text-xs text-slate-500">
                    Reusing this key with the same request returns the existing run.
                  </p>
                </div>

                <div className="space-y-1.5">
                  <Label htmlFor="run-webhook-url">Callback URL (optional)</Label>
                  <Input
                    autoComplete="url"
                    id="run-webhook-url"
                    maxLength={2048}
                    onChange={(event) => setWebhookUrl(event.target.value)}
                    placeholder="https://your-service.example/webhooks/watchtower"
                    type="url"
                    value={webhookUrl}
                  />
                  <p className="text-xs text-slate-500">
                    Sends a signed event when the run ends. Configure a webhook secret in Tenant
                    access first.
                  </p>
                </div>

                {inputError && (
                  <p className="text-sm text-rose-800" role="alert">
                    {inputError}
                  </p>
                )}
                {submitMutation.isError && <ApiErrorNotice error={submitMutation.error} />}
                <Button className="w-full" disabled={submitMutation.isPending} type="submit">
                  {submitMutation.isPending ? (
                    <LoaderCircle aria-hidden="true" className="animate-spin" />
                  ) : (
                    <Play aria-hidden="true" />
                  )}
                  {submitMutation.isPending ? 'Submitting…' : 'Submit run'}
                </Button>
              </form>
            </CardContent>
          </Card>

          <Card className="min-h-[430px]">
            <CardHeader className="flex-row items-start justify-between gap-3">
              <div>
                <CardTitle className="flex items-center gap-2 text-base">
                  <CircleDashed aria-hidden="true" className="size-4 text-blue-700" />
                  Run status
                </CardTitle>
                <CardDescription className="mt-1">
                  Polling the durable status endpoint.
                </CardDescription>
              </div>
              {visibleRunId && (
                <Button
                  aria-label="Refresh run status"
                  disabled={runQuery.isFetching || terminal(runQuery.data?.status)}
                  onClick={() => void runQuery.refetch()}
                  size="icon"
                  variant="ghost"
                >
                  <RotateCw
                    aria-hidden="true"
                    className={`size-4 ${runQuery.isFetching ? 'animate-spin' : ''}`}
                  />
                </Button>
              )}
            </CardHeader>
            <CardContent>
              {!visibleRunId ? (
                <div className="flex min-h-72 flex-col items-center justify-center rounded-lg border border-dashed border-slate-300 px-6 text-center">
                  <Play aria-hidden="true" className="size-6 text-slate-400" />
                  <p className="mt-3 text-sm font-medium text-slate-700">No active run</p>
                  <p className="mt-1 max-w-xs text-xs leading-relaxed text-slate-500">
                    Submit a request to see its ID, execution status, and final output here.
                  </p>
                </div>
              ) : (
                <div className="space-y-5">
                  <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
                    <p className="text-xs text-slate-500">Run ID</p>
                    <p className="mt-1 break-all font-mono text-xs text-slate-900">{visibleRunId}</p>
                  </div>
                  {runQuery.isPending && (
                    <p className="flex items-center gap-2 text-sm text-slate-600">
                      <LoaderCircle aria-hidden="true" className="size-4 animate-spin" />
                      Accepted. Waiting for the first status update…
                    </p>
                  )}
                  {runQuery.isError && <ApiErrorNotice error={runQuery.error} />}
                  {runQuery.data && (
                    <>
                      <div className="flex items-center gap-2">
                        <StatusIcon status={runQuery.data.status} />
                        <span className="text-sm font-medium capitalize text-slate-900">
                          {runQuery.data.status}
                        </span>
                        {!terminal(runQuery.data.status) && (
                          <span className="text-xs text-slate-500">Updating automatically</span>
                        )}
                      </div>
                      {!terminal(runQuery.data.status) && (
                        <div className="space-y-2">
                          <Button
                            disabled={cancelMutation.isPending}
                            onClick={() => cancelMutation.mutate(visibleRunId)}
                            size="sm"
                            variant="destructive"
                          >
                            {cancelMutation.isPending ? (
                              <LoaderCircle aria-hidden="true" className="animate-spin" />
                            ) : (
                              <Ban aria-hidden="true" />
                            )}
                            Request cancellation
                          </Button>
                          {cancelRequestedRunId === visibleRunId && (
                            <p className="text-xs text-amber-800" role="status">
                              Cancellation requested. An in-flight call will finish first.
                            </p>
                          )}
                          {cancelMutation.isError && (
                            <ApiErrorNotice error={cancelMutation.error} />
                          )}
                        </div>
                      )}
                      {runQuery.data.status === 'succeeded' && (
                        <div className="space-y-2">
                          <h2 className="text-sm font-medium text-slate-900">Result</h2>
                          {runQuery.data.result === null ? (
                            <p className="text-sm text-slate-500">Run succeeded with no result.</p>
                          ) : (
                            <ResultValue value={runQuery.data.result} />
                          )}
                        </div>
                      )}
                      {runQuery.data.status === 'failed' && (
                        <div className="space-y-2">
                          <h2 className="text-sm font-medium text-rose-900">Run error</h2>
                          <ResultValue value={runQuery.data.error ?? { message: 'Run failed.' }} />
                        </div>
                      )}
                      <div className="space-y-2 border-t border-slate-200 pt-4">
                        <h2 className="text-sm font-medium text-slate-900">Execution steps</h2>
                        {stepsQuery.isPending && (
                          <p className="text-xs text-slate-500">Loading step history…</p>
                        )}
                        {stepsQuery.isError && <ApiErrorNotice error={stepsQuery.error} />}
                        {stepsQuery.data?.length === 0 && (
                          <p className="text-xs text-slate-500">No steps recorded yet.</p>
                        )}
                        {stepsQuery.data && stepsQuery.data.length > 0 && (
                          <ol className="space-y-2">
                            {stepsQuery.data.map((step) => (
                              <li
                                className="rounded-lg border border-slate-200 bg-white p-3"
                                key={step.step_index}
                              >
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                  <span className="font-mono text-xs font-medium text-slate-800">
                                    Step {step.step_index} · {step.type}
                                  </span>
                                  <span className="text-xs capitalize text-slate-600">
                                    {step.status} · attempt {step.attempt}
                                  </span>
                                </div>
                                {step.error_code && (
                                  <p className="mt-2 text-xs text-rose-800">
                                    {step.error_code}: {step.error_message}
                                  </p>
                                )}
                              </li>
                            ))}
                          </ol>
                        )}
                      </div>
                    </>
                  )}
                </div>
              )}
            </CardContent>
          </Card>
        </div>
      )}
      {tenantApiKey && (
        <Card className="mt-5">
          <CardHeader className="flex flex-wrap items-start justify-between gap-4 sm:flex-row sm:items-end">
            <div>
              <CardTitle className="flex items-center gap-2 text-base">
                <CircleDashed aria-hidden="true" className="size-4 text-blue-700" />
                Run history
              </CardTitle>
              <CardDescription className="mt-1">
                Browse this tenant’s runs and open any run to inspect its status and steps.
              </CardDescription>
            </div>
            <div className="flex flex-wrap gap-2">
              <Label className="sr-only" htmlFor="history-status">
                Filter runs by status
              </Label>
              <select
                className="h-9 rounded-md border border-input bg-background px-3 text-sm"
                id="history-status"
                onChange={(event) => {
                  setHistoryStatus(event.target.value)
                  setHistoryCursor(null)
                }}
                value={historyStatus}
              >
                <option value="">All statuses</option>
                <option value="queued">Queued</option>
                <option value="running">Running</option>
                <option value="succeeded">Succeeded</option>
                <option value="failed">Failed</option>
                <option value="cancelled">Cancelled</option>
              </select>
              <Label className="sr-only" htmlFor="history-agent">
                Filter runs by agent
              </Label>
              <select
                className="h-9 rounded-md border border-input bg-background px-3 text-sm"
                id="history-agent"
                onChange={(event) => {
                  setHistoryAgent(event.target.value)
                  setHistoryCursor(null)
                }}
                value={historyAgent}
              >
                <option value="">All configurations</option>
                {agentsQuery.data?.map((agent) => (
                  <option key={agent.name} value={agent.name}>
                    {agent.name}
                  </option>
                ))}
              </select>
            </div>
          </CardHeader>
          <CardContent>
            {historyQuery.isPending && (
              <p className="py-8 text-center text-sm text-slate-500">Loading run history…</p>
            )}
            {historyQuery.isError && <ApiErrorNotice error={historyQuery.error} />}
            {historyQuery.data?.items.length === 0 && (
              <p className="rounded-lg border border-dashed border-slate-300 p-6 text-center text-sm text-slate-500">
                No runs match these filters.
              </p>
            )}
            {historyQuery.data && historyQuery.data.items.length > 0 && (
              <div className="overflow-x-auto">
                <table className="w-full min-w-[620px] border-collapse text-left text-sm">
                  <thead>
                    <tr className="border-b border-slate-200 text-xs text-slate-500">
                      <th className="px-3 py-2 font-medium">Run</th>
                      <th className="px-3 py-2 font-medium">Configuration</th>
                      <th className="px-3 py-2 font-medium">Status</th>
                      <th className="px-3 py-2 font-medium">Created</th>
                      <th className="px-3 py-2 text-right font-medium">Action</th>
                    </tr>
                  </thead>
                  <tbody>
                    {historyQuery.data.items.map((run) => (
                      <tr className="border-b border-slate-100 last:border-0" key={run.run_id}>
                        <td className="px-3 py-3">
                          <span className="block max-w-48 truncate font-mono text-xs text-slate-700">
                            {run.run_id}
                          </span>
                        </td>
                        <td className="px-3 py-3 text-xs text-slate-600">
                          {run.agent ? `${run.agent} · v${run.agent_version}` : 'Ad hoc'}
                        </td>
                        <td className="px-3 py-3">
                          <span className="inline-flex items-center gap-1.5 text-xs capitalize text-slate-700">
                            <StatusIcon status={run.status} />
                            {run.status}
                          </span>
                        </td>
                        <td className="px-3 py-3 text-xs text-slate-500">
                          {new Date(run.created_at).toLocaleString()}
                        </td>
                        <td className="px-3 py-3 text-right">
                          <Button
                            onClick={() => {
                              setActiveRunId(run.run_id)
                              setActiveRunConnectionId(connectionId)
                            }}
                            size="sm"
                            variant="outline"
                          >
                            Inspect
                          </Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <div className="mt-4 flex items-center justify-between gap-3">
              <p className="text-xs text-slate-500">
                Showing up to 20 runs. New runs may appear between pages.
              </p>
              <Button
                disabled={!historyQuery.data?.next_cursor || historyQuery.isFetching}
                onClick={() => setHistoryCursor(historyQuery.data?.next_cursor ?? null)}
                size="sm"
                variant="outline"
              >
                {historyQuery.isFetching ? (
                  <LoaderCircle aria-hidden="true" className="animate-spin" />
                ) : null}
                Next page
              </Button>
            </div>
          </CardContent>
        </Card>
      )}
    </section>
  )
}
