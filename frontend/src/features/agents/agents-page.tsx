import { useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Bot, Clock3, KeyRound, LoaderCircle, Plus, RotateCw } from 'lucide-react'

import type { ConsolePage } from '@/components/app-shell'
import { ApiErrorNotice } from '@/components/api-error-notice'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { apiRequest } from '@/lib/api/client'
import { useConnectionStore } from '@/stores/connection-store'

type ToolRecord = {
  id: string
  name: string
  description: string
}

type AgentSummary = {
  name: string
  latest_version: number
}

type AgentConfig = {
  system_prompt: string
  model_policy: Record<string, unknown>
  tools: string[]
  limits: Record<string, number>
  key_source: 'platform' | 'tenant'
  tool_definitions: Array<{
    name: string
    url: string
    auth_type: string
    credential_ref: string | null
  }>
}

type AgentVersion = {
  agent: string
  version: number
  config: AgentConfig
}

const emptyPrompt = 'You are a helpful support assistant. Respond clearly and concisely.'

export function AgentsPage({ navigate }: { navigate: (page: ConsolePage) => void }) {
  const tenantApiKey = useConnectionStore((state) => state.tenantApiKey)
  const queryClient = useQueryClient()
  const [name, setName] = useState('')
  const [systemPrompt, setSystemPrompt] = useState(emptyPrompt)
  const [selectedTools, setSelectedTools] = useState<string[]>([])
  const [model, setModel] = useState('fake')
  const [maxSteps, setMaxSteps] = useState('8')
  const [maxDuration, setMaxDuration] = useState('120')
  const [keySource, setKeySource] = useState<'platform' | 'tenant'>('platform')
  const [selectedAgent, setSelectedAgent] = useState<string | null>(null)

  const agentsQuery = useQuery({
    queryKey: ['tenant', 'agents'],
    queryFn: ({ signal }) => apiRequest<AgentSummary[]>('/v1/agents', { signal }, tenantApiKey ?? undefined),
    enabled: tenantApiKey !== null,
  })
  const toolsQuery = useQuery({
    queryKey: ['tenant', 'tools'],
    queryFn: ({ signal }) => apiRequest<ToolRecord[]>('/v1/tools', { signal }, tenantApiKey ?? undefined),
    enabled: tenantApiKey !== null,
  })
  const selectedSummary = agentsQuery.data?.find((agent) => agent.name === selectedAgent)
  const versionQuery = useQuery({
    queryKey: ['tenant', 'agent-version', selectedAgent, selectedSummary?.latest_version],
    queryFn: ({ signal }) =>
      apiRequest<AgentVersion>(
        `/v1/agents/${encodeURIComponent(selectedAgent ?? '')}/versions/${selectedSummary?.latest_version}`,
        { signal },
        tenantApiKey ?? undefined,
      ),
    enabled: tenantApiKey !== null && selectedAgent !== null && selectedSummary !== undefined,
  })
  const publishMutation = useMutation({
    mutationFn: (body: {
      system_prompt: string
      model_policy: Record<string, unknown>
      tools: string[]
      limits: Record<string, number>
      key_source: 'platform' | 'tenant'
    }) =>
      apiRequest<AgentVersion>(
        `/v1/agents/${encodeURIComponent(name.trim())}/versions`,
        { method: 'POST', body: JSON.stringify(body) },
        tenantApiKey ?? undefined,
      ),
    onSuccess: async (version) => {
      setSelectedAgent(version.agent)
      await queryClient.invalidateQueries({ queryKey: ['tenant', 'agents'] })
      await queryClient.invalidateQueries({ queryKey: ['tenant', 'agent-version'] })
    },
  })

  function toggleTool(toolName: string) {
    setSelectedTools((current) =>
      current.includes(toolName) ? current.filter((item) => item !== toolName) : [...current, toolName],
    )
  }

  function publish(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!name.trim() || !systemPrompt.trim()) return
    const steps = Number(maxSteps)
    const duration = Number(maxDuration)
    if (!Number.isInteger(steps) || steps < 1 || steps > 100) return
    if (!Number.isInteger(duration) || duration < 1 || duration > 86_400) return
    publishMutation.mutate({
      system_prompt: systemPrompt.trim(),
      model_policy: { model: model.trim() || 'fake', max_output_tokens: 1024 },
      tools: selectedTools.filter((toolName) =>
        toolsQuery.data?.some((tool) => tool.name === toolName),
      ),
      limits: { max_steps: steps, max_duration_s: duration },
      key_source: keySource,
    })
  }

  return (
    <section>
      <p className="mb-2 text-sm font-medium text-blue-800">Reusable configurations</p>
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-3xl font-semibold tracking-tight text-slate-950">Saved agents</h1>
          <p className="mt-2 max-w-2xl text-sm leading-relaxed text-slate-600">
            Publish immutable configurations that can be selected when submitting a run.
          </p>
        </div>
        {agentsQuery.data && (
          <span className="rounded-full border border-slate-200 bg-white px-3 py-1.5 text-xs text-slate-600">
            {agentsQuery.data.length} {agentsQuery.data.length === 1 ? 'agent' : 'agents'}
          </span>
        )}
      </div>

      {!tenantApiKey ? (
        <Card className="mt-7 max-w-xl">
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base">
              <KeyRound aria-hidden="true" className="size-4 text-blue-700" />
              Connect a tenant to manage agents
            </CardTitle>
            <CardDescription>Agent versions and their tools are tenant-scoped.</CardDescription>
          </CardHeader>
          <CardContent>
            <Button onClick={() => navigate('access')} variant="outline">
              Open tenant access
            </Button>
          </CardContent>
        </Card>
      ) : (
        <div className="mt-7 grid items-start gap-5 xl:grid-cols-[minmax(0,1.05fr)_minmax(370px,0.95fr)]">
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-base">
                <Plus aria-hidden="true" className="size-4 text-blue-700" />
                Publish a version
              </CardTitle>
              <CardDescription>
                Each publish creates a new version; earlier versions remain unchanged.
              </CardDescription>
            </CardHeader>
            <CardContent>
              <form className="space-y-5" onSubmit={publish}>
                <div className="space-y-1.5">
                  <Label htmlFor="agent-name">Agent name</Label>
                  <Input
                    id="agent-name"
                    maxLength={128}
                    onChange={(event) => setName(event.target.value)}
                    placeholder="support-triage"
                    pattern="[A-Za-z][A-Za-z0-9_-]*"
                    required
                    value={name}
                  />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="agent-prompt">System prompt</Label>
                  <Textarea
                    className="min-h-32"
                    id="agent-prompt"
                    maxLength={20000}
                    onChange={(event) => setSystemPrompt(event.target.value)}
                    required
                    value={systemPrompt}
                  />
                </div>
                <fieldset className="space-y-2">
                  <legend className="text-sm font-medium text-slate-900">Tools in this version</legend>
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
                            checked={selectedTools.includes(tool.name)}
                            className="mt-0.5 accent-blue-700"
                            onChange={() => toggleTool(tool.name)}
                            type="checkbox"
                          />
                          <span>
                            <span className="block font-mono text-xs font-medium">{tool.name}</span>
                            <span className="mt-0.5 block text-xs text-slate-500">
                              {tool.description}
                            </span>
                          </span>
                        </label>
                      ))}
                    </div>
                  ) : (
                    <p className="text-xs text-slate-500">
                      No tools registered. You can publish an agent without tools.
                    </p>
                  )}
                </fieldset>
                <details className="rounded-lg border border-slate-200">
                  <summary className="cursor-pointer px-3 py-2.5 text-sm font-medium">
                    Execution options
                  </summary>
                  <div className="grid gap-4 border-t border-slate-200 p-3 sm:grid-cols-2">
                    <div className="space-y-1.5">
                      <Label htmlFor="agent-model">Model</Label>
                      <Input id="agent-model" onChange={(event) => setModel(event.target.value)} value={model} />
                    </div>
                    <div className="space-y-1.5">
                      <Label htmlFor="agent-steps">Maximum steps</Label>
                      <Input
                        id="agent-steps"
                        max="100"
                        min="1"
                        onChange={(event) => setMaxSteps(event.target.value)}
                        type="number"
                        value={maxSteps}
                      />
                    </div>
                    <div className="space-y-1.5">
                      <Label htmlFor="agent-duration">Maximum duration (seconds)</Label>
                      <Input
                        id="agent-duration"
                        max="86400"
                        min="1"
                        onChange={(event) => setMaxDuration(event.target.value)}
                        type="number"
                        value={maxDuration}
                      />
                    </div>
                    <div className="space-y-1.5">
                      <Label htmlFor="agent-key-source">Key source</Label>
                      <select
                        className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
                        id="agent-key-source"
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
                {publishMutation.isError && <ApiErrorNotice error={publishMutation.error} />}
                <Button className="w-full" disabled={publishMutation.isPending} type="submit">
                  {publishMutation.isPending ? (
                    <LoaderCircle aria-hidden="true" className="animate-spin" />
                  ) : (
                    <Plus aria-hidden="true" />
                  )}
                  {publishMutation.isPending ? 'Publishing…' : 'Publish immutable version'}
                </Button>
              </form>
            </CardContent>
          </Card>

          <Card>
            <CardHeader className="flex-row items-start justify-between gap-3">
              <div>
                <CardTitle className="flex items-center gap-2 text-base">
                  <Bot aria-hidden="true" className="size-4 text-blue-700" />
                  Published agents
                </CardTitle>
                <CardDescription className="mt-1">
                  Select an agent to inspect its latest immutable version.
                </CardDescription>
              </div>
              <Button
                aria-label="Refresh agents"
                disabled={agentsQuery.isFetching}
                onClick={() => void agentsQuery.refetch()}
                size="icon"
                variant="ghost"
              >
                <RotateCw className={`size-4 ${agentsQuery.isFetching ? 'animate-spin' : ''}`} />
              </Button>
            </CardHeader>
            <CardContent className="space-y-4">
              {agentsQuery.isPending && <p className="py-6 text-sm text-slate-500">Loading agents…</p>}
              {agentsQuery.isError && <ApiErrorNotice error={agentsQuery.error} />}
              {agentsQuery.data?.length === 0 && (
                <p className="rounded-lg border border-dashed border-slate-300 p-4 text-sm text-slate-500">
                  No saved agents yet. Publish a version to make a reusable configuration.
                </p>
              )}
              {agentsQuery.data?.map((agent) => (
                <button
                  aria-pressed={selectedAgent === agent.name}
                  className={`flex w-full items-center justify-between rounded-lg border p-3 text-left ${
                    selectedAgent === agent.name
                      ? 'border-blue-300 bg-blue-50'
                      : 'border-slate-200 bg-white hover:border-slate-300'
                  }`}
                  key={agent.name}
                  onClick={() => setSelectedAgent(agent.name)}
                  type="button"
                >
                  <span>
                    <span className="block font-mono text-sm font-medium text-slate-900">
                      {agent.name}
                    </span>
                    <span className="mt-1 flex items-center gap-1 text-xs text-slate-500">
                      <Clock3 aria-hidden="true" className="size-3" />
                      Latest version
                    </span>
                  </span>
                  <span className="rounded-full bg-white px-2.5 py-1 text-xs font-semibold text-slate-700">
                    v{agent.latest_version}
                  </span>
                </button>
              ))}
              {selectedAgent && (
                <div className="border-t border-slate-200 pt-4">
                  {versionQuery.isPending && (
                    <p className="flex items-center gap-2 text-sm text-slate-500">
                      <LoaderCircle aria-hidden="true" className="size-4 animate-spin" />
                      Loading version…
                    </p>
                  )}
                  {versionQuery.isError && <ApiErrorNotice error={versionQuery.error} />}
                  {versionQuery.data && (
                    <div className="space-y-3">
                      <div>
                        <p className="text-sm font-medium text-slate-900">
                          {versionQuery.data.agent} · version {versionQuery.data.version}
                        </p>
                        <p className="mt-1 text-xs text-slate-500">
                          Credential values are never included in version details.
                        </p>
                      </div>
                      <pre className="max-h-72 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-slate-50 p-3 font-mono text-xs leading-relaxed text-slate-700">
                        {JSON.stringify(versionQuery.data.config, null, 2)}
                      </pre>
                      <Button
                        onClick={() => navigate('runs')}
                        size="sm"
                        variant="outline"
                      >
                        Use this agent in a run
                      </Button>
                    </div>
                  )}
                </div>
              )}
            </CardContent>
          </Card>
        </div>
      )}
    </section>
  )
}
