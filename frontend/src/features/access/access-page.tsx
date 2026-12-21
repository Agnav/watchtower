import { useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Check,
  Copy,
  KeyRound,
  Link2,
  Plus,
  RotateCw,
  ShieldCheck,
  Unplug,
  UserRoundPlus,
} from 'lucide-react'

import { Button } from '@/components/ui/button'
import { ApiErrorNotice } from '@/components/api-error-notice'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { apiRequest } from '@/lib/api/client'
import { useConnectionStore } from '@/stores/connection-store'
import { connectTenant, disconnectTenant } from './connection'

type TenantCreated = {
  tenant_id: string
  name: string
  api_key_id: string
  api_key: string
}

type ApiKeyMetadata = {
  id: string
  key_prefix: string
  created_at: string
  revoked_at: string | null
}

type ApiKeyCreated = {
  id: string
  key_prefix: string
  api_key: string
}

type ProviderCredential = {
  id: string
  provider: string
  key_last4: string
  created_at: string
}

type OneTimeKey = { label: string; value: string }
type WebhookSecretMetadata = {
  configured: boolean
  key_last4: string | null
  updated_at: string | null
}
type WebhookSecretCreated = WebhookSecretMetadata & { secret: string }

async function copyText(value: string) {
  await navigator.clipboard.writeText(value)
}

export function AccessPage() {
  const queryClient = useQueryClient()
  const tenantApiKey = useConnectionStore((state) => state.tenantApiKey)
  const [tenantKeyInput, setTenantKeyInput] = useState('')
  const [adminToken, setAdminToken] = useState('')
  const [tenantName, setTenantName] = useState('')
  const [providerName, setProviderName] = useState('gemini')
  const [providerKey, setProviderKey] = useState('')
  const [providerKeySaving, setProviderKeySaving] = useState(false)
  const [providerKeyError, setProviderKeyError] = useState<unknown>(null)
  const [oneTimeKey, setOneTimeKey] = useState<OneTimeKey | null>(null)
  const [oneTimeWebhookSecret, setOneTimeWebhookSecret] = useState<string | null>(null)
  const [webhookSecretCopyComplete, setWebhookSecretCopyComplete] = useState(false)
  const [copyComplete, setCopyComplete] = useState(false)
  const [actionError, setActionError] = useState<unknown>(null)

  const keysQuery = useQuery({
    queryKey: ['tenant', 'api-keys'],
    queryFn: ({ signal }) =>
      apiRequest<ApiKeyMetadata[]>('/v1/api-keys', { signal }, tenantApiKey ?? undefined),
    enabled: tenantApiKey !== null,
  })

  const providerCredentialsQuery = useQuery({
    queryKey: ['tenant', 'provider-credentials'],
    queryFn: ({ signal }) =>
      apiRequest<ProviderCredential[]>(
        '/v1/provider-credentials',
        { signal },
        tenantApiKey ?? undefined,
      ),
    enabled: tenantApiKey !== null,
  })
  const webhookSecretQuery = useQuery({
    queryKey: ['tenant', 'webhook-secret'],
    queryFn: ({ signal }) =>
      apiRequest<WebhookSecretMetadata>(
        '/v1/webhook-secret',
        { signal },
        tenantApiKey ?? undefined,
      ),
    enabled: tenantApiKey !== null,
  })

  const tenantMutation = useMutation({
    mutationFn: () =>
      apiRequest<TenantCreated>(
        '/v1/admin/tenants',
        {
          method: 'POST',
          headers: { Authorization: `Bearer ${adminToken.trim()}` },
          body: JSON.stringify({ name: tenantName }),
        },
      ),
  })

  const createKeyMutation = useMutation({
    mutationFn: () =>
      apiRequest<ApiKeyCreated>(
        '/v1/api-keys',
        { method: 'POST' },
        tenantApiKey ?? undefined,
      ),
  })

  const revokeKeyMutation = useMutation({
    mutationFn: (keyId: string) =>
      apiRequest<void>(
        `/v1/api-keys/${encodeURIComponent(keyId)}`,
        { method: 'DELETE' },
        tenantApiKey ?? undefined,
      ),
  })
  const rotateWebhookSecretMutation = useMutation({
    mutationFn: () =>
      apiRequest<WebhookSecretCreated>(
        '/v1/webhook-secret',
        { method: 'POST' },
        tenantApiKey ?? undefined,
      ),
    onSuccess: (created) => {
      setOneTimeWebhookSecret(created.secret)
      setWebhookSecretCopyComplete(false)
      void queryClient.invalidateQueries({ queryKey: ['tenant', 'webhook-secret'] })
    },
  })

  async function handleConnect(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!tenantKeyInput.trim()) return
    setActionError(null)
    try {
      await apiRequest<ApiKeyMetadata[]>('/v1/api-keys', {}, tenantKeyInput.trim())
      await connectTenant(tenantKeyInput)
      setTenantKeyInput('')
      setOneTimeKey(null)
      setOneTimeWebhookSecret(null)
      setCopyComplete(false)
    } catch (error) {
      setActionError(error)
    }
  }

  async function handleDisconnect() {
    await disconnectTenant()
    setOneTimeKey(null)
    setOneTimeWebhookSecret(null)
    setProviderKey('')
    setProviderKeyError(null)
  }

  async function handleStoreProviderKey(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const secret = providerKey.trim()
    if (!secret) return
    setProviderKey('')
    setProviderKeyError(null)
    setProviderKeySaving(true)
    try {
      await apiRequest<ProviderCredential>(
        '/v1/provider-credentials',
        {
          method: 'PUT',
          body: JSON.stringify({ provider: providerName, api_key: secret }),
        },
        tenantApiKey ?? undefined,
      )
      await queryClient.invalidateQueries({ queryKey: ['tenant', 'provider-credentials'] })
    } catch (error) {
      setProviderKeyError(error)
    } finally {
      setProviderKeySaving(false)
    }
  }

  async function handleRevokeProviderKey(credentialId: string) {
    setProviderKeyError(null)
    if (!window.confirm('Revoke this provider key? Runs using it will no longer be able to use it.')) {
      return
    }
    try {
      await apiRequest<void>(
        `/v1/provider-credentials/${encodeURIComponent(credentialId)}`,
        { method: 'DELETE' },
        tenantApiKey ?? undefined,
      )
      await queryClient.invalidateQueries({ queryKey: ['tenant', 'provider-credentials'] })
    } catch (error) {
      setProviderKeyError(error)
    }
  }

  async function handleCreateTenant(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setActionError(null)
    setCopyComplete(false)
    try {
      const created = await tenantMutation.mutateAsync()
      tenantMutation.reset()
      setOneTimeKey({ label: `First key for ${created.name}`, value: created.api_key })
      setTenantName('')
    } catch (error) {
      setActionError(error)
    } finally {
      setAdminToken('')
    }
  }

  async function handleCreateKey() {
    setActionError(null)
    setCopyComplete(false)
    try {
      const created = await createKeyMutation.mutateAsync()
      createKeyMutation.reset()
      setOneTimeKey({ label: `New key (${created.key_prefix})`, value: created.api_key })
      await queryClient.invalidateQueries({ queryKey: ['tenant', 'api-keys'] })
    } catch (error) {
      setActionError(error)
    }
  }

  async function handleRevoke(keyId: string) {
    setActionError(null)
    if (!window.confirm('Revoke this API key? Requests using it will stop working immediately.')) {
      return
    }
    try {
      await revokeKeyMutation.mutateAsync(keyId)
      await queryClient.invalidateQueries({ queryKey: ['tenant', 'api-keys'] })
    } catch (error) {
      setActionError(error)
    }
  }

  async function handleCopyKey() {
    if (!oneTimeKey) return
    try {
      await copyText(oneTimeKey.value)
      setCopyComplete(true)
    } catch {
      setActionError(new Error('Clipboard access is unavailable. Select and copy the key manually.'))
    }
  }

  async function handleRotateWebhookSecret() {
    if (
      webhookSecretQuery.data?.configured &&
      !window.confirm(
        'Rotate the webhook signing secret? New terminal events will use the new secret.',
      )
    ) {
      return
    }
    setActionError(null)
    try {
      await rotateWebhookSecretMutation.mutateAsync()
    } catch (error) {
      setActionError(error)
    }
  }

  async function handleCopyWebhookSecret() {
    if (!oneTimeWebhookSecret) return
    try {
      await copyText(oneTimeWebhookSecret)
      setWebhookSecretCopyComplete(true)
    } catch {
      setActionError(
        new Error('Clipboard access is unavailable. Select and copy the secret manually.'),
      )
    }
  }

  return (
    <section className="max-w-5xl">
      <p className="mb-2 text-sm font-medium text-blue-800">Identity and credentials</p>
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-3xl font-semibold tracking-tight text-slate-950">Tenant access</h1>
          <p className="mt-2 max-w-xl text-sm leading-relaxed text-slate-600">
            Tenant API keys are shown once and held in memory only.
          </p>
        </div>
        {tenantApiKey && (
          <Button onClick={() => void handleDisconnect()} variant="outline">
            <Unplug aria-hidden="true" />
            Disconnect
          </Button>
        )}
      </div>

      {actionError ? (
        <div className="mt-5">
          <ApiErrorNotice error={actionError} />
        </div>
      ) : null}

      <div className="mt-7 grid gap-5 xl:grid-cols-[minmax(0,0.85fr)_minmax(0,1.15fr)]">
        <div className="space-y-5">
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-base">
                <Link2 aria-hidden="true" className="size-4 text-blue-700" />
                Connect a tenant
              </CardTitle>
              <CardDescription>Use an existing tenant API key for tenant operations.</CardDescription>
            </CardHeader>
            <CardContent>
              {tenantApiKey ? (
                <div className="flex items-start gap-3 rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-900">
                  <ShieldCheck aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
                  <div>
                    <p className="font-medium">Tenant key is active in this tab</p>
                    <p className="mt-1 font-mono text-xs text-emerald-800">
                      {tenantApiKey.slice(0, 20)}••••••••••••
                    </p>
                  </div>
                </div>
              ) : (
                <form className="space-y-3" onSubmit={handleConnect}>
                  <Label htmlFor="tenant-api-key">Tenant API key</Label>
                  <Input
                    autoComplete="off"
                    id="tenant-api-key"
                    onChange={(event) => setTenantKeyInput(event.target.value)}
                    placeholder="ag_live_…"
                    type="password"
                    value={tenantKeyInput}
                  />
                  <Button className="w-full" disabled={!tenantKeyInput.trim()} type="submit">
                    <KeyRound aria-hidden="true" />
                    Connect tenant
                  </Button>
                </form>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-base">
                <UserRoundPlus aria-hidden="true" className="size-4 text-blue-700" />
                Create a tenant
              </CardTitle>
              <CardDescription>
                The admin token is sent for this request only and cleared afterward.
              </CardDescription>
            </CardHeader>
            <CardContent>
              <form className="space-y-3" onSubmit={handleCreateTenant}>
                <div className="space-y-1.5">
                  <Label htmlFor="tenant-name">Tenant name</Label>
                  <Input
                    id="tenant-name"
                    maxLength={200}
                    onChange={(event) => setTenantName(event.target.value)}
                    placeholder="Example workspace"
                    required
                    value={tenantName}
                  />
                </div>
                <div className="space-y-1.5">
                  <Label htmlFor="admin-token">Admin token</Label>
                  <Input
                    autoComplete="off"
                    id="admin-token"
                    onChange={(event) => setAdminToken(event.target.value)}
                    placeholder="Enter admin token"
                    required
                    type="password"
                    value={adminToken}
                  />
                </div>
                <Button
                  className="w-full"
                  disabled={tenantMutation.isPending || !adminToken.trim() || !tenantName.trim()}
                  type="submit"
                >
                  {tenantMutation.isPending ? 'Creating…' : 'Create tenant'}
                </Button>
              </form>
            </CardContent>
          </Card>
        </div>

        <Card className="min-h-[260px]">
          <CardHeader className="flex-row items-start justify-between gap-3">
            <div>
              <CardTitle className="flex items-center gap-2 text-base">
                <KeyRound aria-hidden="true" className="size-4 text-blue-700" />
                API keys
              </CardTitle>
              <CardDescription className="mt-1">
                {tenantApiKey ? 'Manage keys for the connected tenant.' : 'Connect a tenant to manage its keys.'}
              </CardDescription>
            </div>
            {tenantApiKey && (
              <Button
                disabled={createKeyMutation.isPending}
                onClick={() => void handleCreateKey()}
                size="sm"
                variant="outline"
              >
                <Plus aria-hidden="true" />
                Issue key
              </Button>
            )}
          </CardHeader>
          <CardContent>
            {oneTimeKey && (
              <div className="mb-4 rounded-lg border border-blue-200 bg-blue-50 p-4">
                <div className="flex items-center gap-2 text-sm font-medium text-blue-950">
                  <KeyRound aria-hidden="true" className="size-4" />
                  {oneTimeKey.label}
                </div>
                <p className="mt-2 break-all rounded-md border border-blue-200 bg-white p-2 font-mono text-xs text-slate-800">
                  {oneTimeKey.value}
                </p>
                <div className="mt-3 flex flex-wrap gap-2">
                  <Button onClick={() => void handleCopyKey()} size="sm">
                    {copyComplete ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
                    {copyComplete ? 'Copied' : 'Copy key'}
                  </Button>
                  <Button
                    onClick={() => {
                      void connectTenant(oneTimeKey.value)
                      setOneTimeKey(null)
                      setCopyComplete(false)
                    }}
                    size="sm"
                    variant="outline"
                  >
                    Connect with this key
                  </Button>
                  <Button
                    onClick={() => {
                      setOneTimeKey(null)
                      setCopyComplete(false)
                    }}
                    size="sm"
                    variant="ghost"
                  >
                    Dismiss
                  </Button>
                </div>
                <p className="mt-2 text-xs text-blue-900">
                  Save it now. Watchtower will not show the full key again.
                </p>
              </div>
            )}

            {!tenantApiKey && !oneTimeKey && (
              <div className="flex min-h-36 flex-col items-center justify-center rounded-lg border border-dashed border-slate-300 px-5 text-center">
                <KeyRound aria-hidden="true" className="size-5 text-slate-400" />
                <p className="mt-2 text-sm font-medium text-slate-700">No tenant connected</p>
                <p className="mt-1 text-xs text-slate-500">Connect a key to list or manage tenant credentials.</p>
              </div>
            )}

            {tenantApiKey && keysQuery.isPending && (
              <p className="py-6 text-sm text-slate-500">Loading tenant keys…</p>
            )}
            {tenantApiKey && keysQuery.isError && <ApiErrorNotice error={keysQuery.error} />}
            {tenantApiKey && keysQuery.data && (
              <ul className="divide-y divide-slate-200">
                {keysQuery.data.length === 0 && (
                  <li className="py-6 text-center text-sm text-slate-500">No keys found.</li>
                )}
                {keysQuery.data.map((key) => (
                  <li className="flex flex-wrap items-center justify-between gap-3 py-3" key={key.id}>
                    <div className="min-w-0">
                      <p className="font-mono text-sm text-slate-900">{key.key_prefix}••••••••</p>
                      <p className="mt-1 text-xs text-slate-500">
                        Created {new Date(key.created_at).toLocaleString()}
                        {key.revoked_at ? ` · revoked ${new Date(key.revoked_at).toLocaleString()}` : ''}
                      </p>
                    </div>
                    {key.revoked_at ? (
                      <span className="text-xs text-slate-500">Revoked</span>
                    ) : key.key_prefix === tenantApiKey?.slice(0, key.key_prefix.length) ? (
                      <span className="text-xs text-slate-500">Connected key</span>
                    ) : (
                      <Button
                        disabled={revokeKeyMutation.isPending}
                        onClick={() => void handleRevoke(key.id)}
                        size="sm"
                        variant="outline"
                      >
                        Revoke
                      </Button>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>
      </div>
      {tenantApiKey && (
        <Card className="mt-5">
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base">
              <ShieldCheck aria-hidden="true" className="size-4 text-blue-700" />
              Provider keys
            </CardTitle>
            <CardDescription>
              Store tenant-owned keys for BYOK runs. Full secrets are never shown after saving.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-5">
            {providerKeyError ? <ApiErrorNotice error={providerKeyError} /> : null}
            <form
              className="grid gap-3 sm:grid-cols-[minmax(140px,0.7fr)_minmax(220px,1fr)_auto] sm:items-end"
              onSubmit={handleStoreProviderKey}
            >
              <div className="space-y-1.5">
                <Label htmlFor="provider-name">Provider</Label>
                <select
                  className="flex h-10 w-full rounded-md border border-input bg-background px-3 py-2 text-sm"
                  id="provider-name"
                  onChange={(event) => setProviderName(event.target.value)}
                  value={providerName}
                >
                  <option value="gemini">Gemini</option>
                  <option value="openai_compat">OpenAI-compatible</option>
                </select>
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="provider-api-key">Provider API key</Label>
                <Input
                  autoComplete="off"
                  id="provider-api-key"
                  onChange={(event) => setProviderKey(event.target.value)}
                  placeholder="Enter provider key"
                  type="password"
                  value={providerKey}
                />
              </div>
              <Button disabled={providerKeySaving || !providerKey.trim()} type="submit">
                {providerKeySaving ? 'Saving…' : 'Save provider key'}
              </Button>
            </form>
            {providerCredentialsQuery.isError && (
              <ApiErrorNotice error={providerCredentialsQuery.error} />
            )}
            {providerCredentialsQuery.isPending ? (
              <p className="py-3 text-sm text-slate-500">Loading provider keys…</p>
            ) : providerCredentialsQuery.data?.length === 0 ? (
              <p className="rounded-lg border border-dashed border-slate-300 p-4 text-center text-sm text-slate-500">
                No provider keys stored for this tenant.
              </p>
            ) : (
              <ul className="divide-y divide-slate-200">
                {providerCredentialsQuery.data?.map((credential) => (
                  <li
                    className="flex flex-wrap items-center justify-between gap-3 py-3"
                    key={credential.id}
                  >
                    <div>
                      <p className="font-medium text-sm text-slate-900">
                        {credential.provider}
                        <span className="ml-2 font-mono text-xs text-slate-500">
                          ending in {credential.key_last4}
                        </span>
                      </p>
                      <p className="mt-1 text-xs text-slate-500">
                        Added {new Date(credential.created_at).toLocaleString()}
                      </p>
                    </div>
                    <Button
                      onClick={() => void handleRevokeProviderKey(credential.id)}
                      size="sm"
                      variant="outline"
                    >
                      Revoke
                    </Button>
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>
      )}
      {tenantApiKey && (
        <Card className="mt-5">
          <CardHeader className="flex-row items-start justify-between gap-3">
            <div>
              <CardTitle className="flex items-center gap-2 text-base">
                <ShieldCheck aria-hidden="true" className="size-4 text-blue-700" />
                Webhook signing secret
              </CardTitle>
              <CardDescription className="mt-1">
                Sign terminal-run callbacks. The secret is shown only when created or rotated.
              </CardDescription>
            </div>
            <Button
              disabled={rotateWebhookSecretMutation.isPending || webhookSecretQuery.isPending}
              onClick={() => void handleRotateWebhookSecret()}
              size="sm"
              variant="outline"
            >
              <RotateCw aria-hidden="true" />
              {rotateWebhookSecretMutation.isPending
                ? 'Working…'
                : webhookSecretQuery.data?.configured
                  ? 'Rotate secret'
                  : 'Create secret'}
            </Button>
          </CardHeader>
          <CardContent className="space-y-4">
            {webhookSecretQuery.isError ? (
              <ApiErrorNotice error={webhookSecretQuery.error} />
            ) : webhookSecretQuery.isPending ? (
              <p className="text-sm text-slate-500">Loading webhook secret status…</p>
            ) : webhookSecretQuery.data?.configured ? (
              <p className="text-sm text-slate-700">
                Active secret ending in{' '}
                <span className="font-mono font-medium">{webhookSecretQuery.data.key_last4}</span>
                {webhookSecretQuery.data.updated_at
                  ? ` · rotated ${new Date(webhookSecretQuery.data.updated_at).toLocaleString()}`
                  : ''}
              </p>
            ) : (
              <p className="text-sm text-slate-600">
                Create a secret before submitting a run with a callback URL.
              </p>
            )}
            {oneTimeWebhookSecret && (
              <div className="rounded-lg border border-blue-200 bg-blue-50 p-4">
                <p className="text-sm font-medium text-blue-950">Save this secret now</p>
                <p className="mt-2 break-all rounded-md border border-blue-200 bg-white p-2 font-mono text-xs text-slate-800">
                  {oneTimeWebhookSecret}
                </p>
                <div className="mt-3 flex flex-wrap gap-2">
                  <Button onClick={() => void handleCopyWebhookSecret()} size="sm">
                    {webhookSecretCopyComplete ? (
                      <Check aria-hidden="true" />
                    ) : (
                      <Copy aria-hidden="true" />
                    )}
                    {webhookSecretCopyComplete ? 'Copied' : 'Copy secret'}
                  </Button>
                  <Button
                    onClick={() => {
                      setOneTimeWebhookSecret(null)
                      setWebhookSecretCopyComplete(false)
                    }}
                    size="sm"
                    variant="ghost"
                  >
                    Dismiss
                  </Button>
                </div>
                <p className="mt-2 text-xs text-blue-900">
                  Watchtower will not show the full secret again after you dismiss it.
                </p>
              </div>
            )}
          </CardContent>
        </Card>
      )}
    </section>
  )
}
