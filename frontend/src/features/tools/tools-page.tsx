import { useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Boxes, Plus, RefreshCw, Trash2 } from 'lucide-react'

import { ApiErrorNotice } from '@/components/api-error-notice'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { apiRequest } from '@/lib/api/client'
import { useConnectionStore } from '@/stores/connection-store'
import type { ConsolePage } from '@/components/app-shell'

type ToolRecord = {
  id: string
  name: string
  description: string
  url: string
  input_schema: Record<string, unknown>
  auth_type: 'none' | 'bearer'
  timeout_ms: number
}

type ToolCreate = {
  name: string
  description: string
  url: string
  input_schema: Record<string, unknown>
  auth: { type: 'none' } | { type: 'bearer'; secret: string }
  timeout_ms: number
}

const mockSchema = JSON.stringify(
  {
    type: 'object',
    properties: {
      subject: { type: 'string', minLength: 1, maxLength: 200 },
      description: { type: 'string', minLength: 1, maxLength: 4000 },
    },
    required: ['subject', 'description'],
    additionalProperties: false,
  },
  null,
  2,
)

const emptySchema = JSON.stringify(
  {
    type: 'object',
    properties: {},
    additionalProperties: false,
  },
  null,
  2,
)

export function ToolsPage({ navigate }: { navigate: (page: ConsolePage) => void }) {
  const queryClient = useQueryClient()
  const tenantApiKey = useConnectionStore((state) => state.tenantApiKey)
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [url, setUrl] = useState('')
  const [inputSchemaText, setInputSchemaText] = useState(emptySchema)
  const [authType, setAuthType] = useState<'none' | 'bearer'>('none')
  const [bearerSecret, setBearerSecret] = useState('')
  const [timeoutMs, setTimeoutMs] = useState('5000')
  const [formError, setFormError] = useState<string | null>(null)
  const [actionError, setActionError] = useState<unknown>(null)

  const toolsQuery = useQuery({
    queryKey: ['tenant', 'tools'],
    queryFn: ({ signal }) =>
      apiRequest<ToolRecord[]>('/v1/tools', { signal }, tenantApiKey ?? undefined),
    enabled: tenantApiKey !== null,
  })

  const createMutation = useMutation({
    mutationFn: (body: ToolCreate) =>
      apiRequest<ToolRecord>(
        '/v1/tools',
        { method: 'POST', body: JSON.stringify(body) },
        tenantApiKey ?? undefined,
      ),
  })

  const deleteMutation = useMutation({
    mutationFn: (toolName: string) =>
      apiRequest<void>(
        `/v1/tools/${encodeURIComponent(toolName)}`,
        { method: 'DELETE' },
        tenantApiKey ?? undefined,
      ),
  })

  function fillMockTool() {
    setName('create_ticket')
    setDescription('Create a support ticket')
    setUrl('http://mock-tools:8081/tools/create_ticket')
    setInputSchemaText(mockSchema)
    setAuthType('none')
    setBearerSecret('')
    setTimeoutMs('5000')
    setFormError(null)
  }

  async function handleCreate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setActionError(null)
    setFormError(null)

    let inputSchema: unknown
    try {
      inputSchema = JSON.parse(inputSchemaText)
    } catch {
      setFormError('Input schema must be valid JSON.')
      return
    }
    if (inputSchema === null || Array.isArray(inputSchema) || typeof inputSchema !== 'object') {
      setFormError('Input schema must be a JSON object.')
      return
    }

    const parsedTimeout = Number(timeoutMs)
    if (!Number.isInteger(parsedTimeout) || parsedTimeout < 100 || parsedTimeout > 30_000) {
      setFormError('Timeout must be a whole number from 100 to 30000 milliseconds.')
      return
    }

    const body: ToolCreate = {
      name: name.trim(),
      description: description.trim(),
      url: url.trim(),
      input_schema: inputSchema as Record<string, unknown>,
      auth:
        authType === 'bearer'
          ? { type: 'bearer', secret: bearerSecret }
          : { type: 'none' },
      timeout_ms: parsedTimeout,
    }

    try {
      await createMutation.mutateAsync(body)
      createMutation.reset()
      setName('')
      setDescription('')
      setUrl('')
      setInputSchemaText(emptySchema)
      setAuthType('none')
      setBearerSecret('')
      setTimeoutMs('5000')
      await queryClient.invalidateQueries({ queryKey: ['tenant', 'tools'] })
    } catch (error) {
      setActionError(error)
    } finally {
      setBearerSecret('')
      createMutation.reset()
    }
  }

  async function handleDelete(tool: ToolRecord) {
    if (!window.confirm(`Delete “${tool.name}”? Runs that have not called it yet may fail.`)) {
      return
    }
    setActionError(null)
    try {
      await deleteMutation.mutateAsync(tool.name)
      await queryClient.invalidateQueries({ queryKey: ['tenant', 'tools'] })
    } catch (error) {
      setActionError(error)
    }
  }

  return (
    <section className="max-w-6xl">
      <p className="mb-2 text-sm font-medium text-blue-800">Tenant integrations</p>
      <h1 className="text-3xl font-semibold tracking-tight text-slate-950">Client tools</h1>
      <p className="mt-2 max-w-2xl text-sm leading-relaxed text-slate-600">
        Register the HTTP endpoints a run may call. M1 has no edit endpoint; delete and recreate a
        tool to change its configuration.
      </p>

      {!tenantApiKey ? (
        <Card className="mt-7 max-w-xl">
          <CardHeader>
            <CardTitle className="text-base">Connect a tenant to continue</CardTitle>
            <CardDescription>Tools are private to each tenant.</CardDescription>
          </CardHeader>
          <CardContent>
            <Button onClick={() => navigate('access')} variant="outline">
              Open tenant access
            </Button>
          </CardContent>
        </Card>
      ) : (
        <div className="mt-7 grid gap-5 xl:grid-cols-[minmax(340px,0.85fr)_minmax(0,1.15fr)]">
          <Card className="h-fit">
            <CardHeader>
              <div className="flex items-start justify-between gap-3">
                <div>
                  <CardTitle className="flex items-center gap-2 text-base">
                    <Plus aria-hidden="true" className="size-4 text-blue-700" />
                    Register a tool
                  </CardTitle>
                  <CardDescription className="mt-1">
                    URLs must satisfy the server’s outbound safety policy.
                  </CardDescription>
                </div>
                <Button onClick={fillMockTool} size="sm" type="button" variant="outline">
                  <Boxes aria-hidden="true" />
                  Mock ticket
                </Button>
              </div>
            </CardHeader>
            <CardContent>
              <form className="space-y-4" onSubmit={handleCreate}>
                <div className="grid gap-3 sm:grid-cols-2">
                  <div className="space-y-1.5">
                    <Label htmlFor="tool-name">Name</Label>
                    <Input
                      id="tool-name"
                      maxLength={128}
                      onChange={(event) => setName(event.target.value)}
                      pattern="[A-Za-z][A-Za-z0-9_-]*"
                      placeholder="create_ticket"
                      required
                      value={name}
                    />
                  </div>
                  <div className="space-y-1.5">
                    <Label htmlFor="tool-timeout">Timeout (ms)</Label>
                    <Input
                      id="tool-timeout"
                      max="30000"
                      min="100"
                      onChange={(event) => setTimeoutMs(event.target.value)}
                      required
                      type="number"
                      value={timeoutMs}
                    />
                  </div>
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="tool-description">Description</Label>
                  <Input
                    id="tool-description"
                    maxLength={2000}
                    onChange={(event) => setDescription(event.target.value)}
                    required
                    value={description}
                  />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="tool-url">HTTP URL</Label>
                  <Input
                    autoCapitalize="off"
                    autoComplete="url"
                    id="tool-url"
                    maxLength={2048}
                    onChange={(event) => setUrl(event.target.value)}
                    placeholder="https://tools.example.com/actions"
                    required
                    spellCheck={false}
                    type="url"
                    value={url}
                  />
                  <p className="text-xs text-slate-500">
                    HTTPS is required except for the exact local mock service.
                  </p>
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="tool-auth">Authentication</Label>
                  <select
                    className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    id="tool-auth"
                    onChange={(event) => setAuthType(event.target.value as 'none' | 'bearer')}
                    value={authType}
                  >
                    <option value="none">No authentication</option>
                    <option value="bearer">Bearer token</option>
                  </select>
                </div>
                {authType === 'bearer' && (
                  <div className="space-y-1.5">
                    <Label htmlFor="tool-secret">Bearer token</Label>
                    <Input
                      autoComplete="new-password"
                      id="tool-secret"
                      onChange={(event) => setBearerSecret(event.target.value)}
                      required
                      type="password"
                      value={bearerSecret}
                    />
                    <p className="text-xs text-slate-500">
                      Encrypted by the API and never returned in tool listings.
                    </p>
                  </div>
                )}
                <div className="space-y-1.5">
                  <Label htmlFor="tool-schema">Input JSON Schema</Label>
                  <Textarea
                    className="min-h-52 font-mono text-xs leading-relaxed"
                    id="tool-schema"
                    onChange={(event) => setInputSchemaText(event.target.value)}
                    required
                    spellCheck={false}
                    value={inputSchemaText}
                  />
                </div>
                {formError && (
                  <p className="text-sm text-rose-800" role="alert">
                    {formError}
                  </p>
                )}
                {actionError ? <ApiErrorNotice error={actionError} /> : null}
                <Button className="w-full" disabled={createMutation.isPending} type="submit">
                  {createMutation.isPending ? 'Registering…' : 'Register tool'}
                </Button>
              </form>
            </CardContent>
          </Card>

          <Card className="min-h-[360px]">
            <CardHeader className="flex-row items-start justify-between gap-3">
              <div>
                <CardTitle className="flex items-center gap-2 text-base">
                  <Boxes aria-hidden="true" className="size-4 text-blue-700" />
                  Registered tools
                </CardTitle>
                <CardDescription className="mt-1">
                  Available to runs when their names are selected.
                </CardDescription>
              </div>
              <Button
                aria-label="Refresh tool list"
                disabled={toolsQuery.isFetching}
                onClick={() => void toolsQuery.refetch()}
                size="icon"
                variant="ghost"
              >
                <RefreshCw
                  aria-hidden="true"
                  className={`size-4 ${toolsQuery.isFetching ? 'animate-spin' : ''}`}
                />
              </Button>
            </CardHeader>
            <CardContent>
              {toolsQuery.isPending && <p className="py-8 text-sm text-slate-500">Loading tools…</p>}
              {toolsQuery.isError && <ApiErrorNotice error={toolsQuery.error} />}
              {toolsQuery.data?.length === 0 && (
                <div className="flex min-h-52 flex-col items-center justify-center rounded-lg border border-dashed border-slate-300 px-6 text-center">
                  <Boxes aria-hidden="true" className="size-6 text-slate-400" />
                  <p className="mt-3 text-sm font-medium text-slate-700">No tools registered</p>
                  <p className="mt-1 text-xs leading-relaxed text-slate-500">
                    Register a secure endpoint or start with the local mock ticket example.
                  </p>
                </div>
              )}
              {toolsQuery.data && toolsQuery.data.length > 0 && (
                <ul className="divide-y divide-slate-200">
                  {toolsQuery.data.map((tool) => (
                    <li className="py-4" key={tool.id}>
                      <div className="flex flex-wrap items-start justify-between gap-3">
                        <div className="min-w-0">
                          <div className="flex flex-wrap items-center gap-2">
                            <h2 className="font-mono text-sm font-semibold text-slate-950">
                              {tool.name}
                            </h2>
                            <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] text-slate-600">
                              {tool.auth_type === 'bearer' ? 'Bearer auth' : 'No auth'}
                            </span>
                            <span className="text-xs text-slate-500">{tool.timeout_ms} ms</span>
                          </div>
                          <p className="mt-1 text-sm text-slate-700">{tool.description}</p>
                          <p className="mt-2 break-all font-mono text-xs text-slate-600">
                            {tool.url}
                          </p>
                          <details className="mt-2">
                            <summary className="cursor-pointer text-xs text-slate-500">
                              View input schema
                            </summary>
                            <pre className="mt-2 overflow-auto rounded-md bg-slate-50 p-3 text-xs text-slate-700">
                              {JSON.stringify(tool.input_schema, null, 2)}
                            </pre>
                          </details>
                        </div>
                        <Button
                          aria-label={`Delete ${tool.name}`}
                          disabled={deleteMutation.isPending}
                          onClick={() => void handleDelete(tool)}
                          size="icon"
                          variant="ghost"
                        >
                          <Trash2 aria-hidden="true" className="size-4 text-rose-700" />
                        </Button>
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </CardContent>
          </Card>
        </div>
      )}
    </section>
  )
}
