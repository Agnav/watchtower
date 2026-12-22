import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { ApiErrorNotice } from '@/components/api-error-notice'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { apiRequest } from '@/lib/api/client'
import { useConnectionStore } from '@/stores/connection-store'

type ApiKey = { id: string; key_prefix: string; created_at: string; revoked_at: string | null }
type Credential = { id: string; provider: string; key_last4: string; created_at: string }
type Project = {
  id: string
  name: string
  monthly_budget_micros: number | null
  deleted_at: string | null
}
type Member = {
  user_id: string
  role: 'admin' | 'member'
  scope: 'all_projects' | 'selected_projects'
  project_ids: string[]
}
type MemberDraft = Pick<Member, 'role' | 'scope' | 'project_ids'>

export function AccessPage() {
  const queryClient = useQueryClient()
  const projectId = useConnectionStore((state) => state.selectedProjectId)
  const [provider, setProvider] = useState('openai')
  const [apiKey, setApiKey] = useState('')
  const [projectName, setProjectName] = useState('')
  const [inviteEmail, setInviteEmail] = useState('')
  const [inviteRole, setInviteRole] = useState<'admin' | 'member'>('member')
  const [inviteScope, setInviteScope] = useState<'all_projects' | 'selected_projects'>(
    'all_projects',
  )
  const [inviteProjectIds, setInviteProjectIds] = useState<string[]>([])
  const [memberDrafts, setMemberDrafts] = useState<Record<string, MemberDraft>>({})
  const [oneTimeKey, setOneTimeKey] = useState<string | null>(null)
  const [oneTimeWebhook, setOneTimeWebhook] = useState<string | null>(null)
  const meQuery = useQuery({
    queryKey: ['me'],
    queryFn: ({ signal }) => apiRequest<{ role: 'admin' | 'member' }>('/v1/me', { signal }),
  })
  const isAdmin = meQuery.data?.role === 'admin'
  const keysQuery = useQuery({
    queryKey: ['project', projectId, 'api-keys'],
    queryFn: ({ signal }) => apiRequest<ApiKey[]>('/v1/api-keys', { signal }),
    enabled: Boolean(projectId && isAdmin),
  })
  const credentialsQuery = useQuery({
    queryKey: ['credentials'],
    queryFn: ({ signal }) => apiRequest<Credential[]>('/v1/provider-credentials', { signal }),
    enabled: isAdmin,
  })
  const projectsQuery = useQuery({
    queryKey: ['projects'],
    queryFn: ({ signal }) => apiRequest<Project[]>('/v1/projects', { signal }),
  })
  const membersQuery = useQuery({
    queryKey: ['members'],
    queryFn: ({ signal }) => apiRequest<Member[]>('/v1/members', { signal }),
    enabled: isAdmin,
  })
  const webhookQuery = useQuery({
    queryKey: ['project', projectId, 'webhook-secret'],
    queryFn: ({ signal }) =>
      apiRequest<{ configured: boolean; key_last4: string | null }>(
        '/v1/webhook-secret',
        { signal },
      ),
    enabled: Boolean(projectId && isAdmin),
  })
  const createKey = useMutation({
    mutationFn: () => apiRequest<{ api_key: string }>('/v1/api-keys', { method: 'POST' }),
    onSuccess: async (result) => {
      setOneTimeKey(result.api_key)
      await queryClient.invalidateQueries({ queryKey: ['project', projectId, 'api-keys'] })
    },
  })
  const revokeKey = useMutation({
    mutationFn: (id: string) =>
      apiRequest<void>(`/v1/api-keys/${id}`, { method: 'DELETE' }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['project', projectId, 'api-keys'] }),
  })
  const saveCredential = useMutation({
    mutationFn: () =>
      apiRequest<Credential>('/v1/provider-credentials', {
        method: 'PUT',
        body: JSON.stringify({ provider, api_key: apiKey }),
      }),
    onSuccess: async () => {
      setApiKey('')
      await queryClient.invalidateQueries({ queryKey: ['credentials'] })
    },
  })
  const revokeCredential = useMutation({
    mutationFn: (id: string) =>
      apiRequest<void>(`/v1/provider-credentials/${id}`, { method: 'DELETE' }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['credentials'] }),
  })
  const createProject = useMutation({
    mutationFn: () =>
      apiRequest<Project>('/v1/projects', {
        method: 'POST',
        body: JSON.stringify({ name: projectName }),
      }),
    onSuccess: async () => {
      setProjectName('')
      await queryClient.invalidateQueries({ queryKey: ['projects'] })
      await queryClient.invalidateQueries({ queryKey: ['me'] })
    },
  })
  const deleteProject = useMutation({
    mutationFn: (id: string) => apiRequest<void>(`/v1/projects/${id}`, { method: 'DELETE' }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ['projects'] })
      await queryClient.invalidateQueries({ queryKey: ['me'] })
    },
  })
  const invite = useMutation({
    mutationFn: () =>
      apiRequest('/v1/invitations', {
        method: 'POST',
        body: JSON.stringify({
          email: inviteEmail,
          role: inviteRole,
          scope: inviteRole === 'admin' ? 'all_projects' : inviteScope,
          project_ids: inviteRole === 'member' && inviteScope === 'selected_projects'
            ? inviteProjectIds
            : [],
        }),
      }),
    onSuccess: async () => {
      setInviteEmail('')
      setInviteProjectIds([])
      await queryClient.invalidateQueries({ queryKey: ['members'] })
    },
  })
  const updateMember = useMutation({
    mutationFn: ({ userId, draft }: { userId: string; draft: MemberDraft }) =>
      apiRequest(`/v1/members/${encodeURIComponent(userId)}`, {
        method: 'PATCH',
        body: JSON.stringify({
          role: draft.role,
          scope: draft.role === 'admin' ? 'all_projects' : draft.scope,
          project_ids:
            draft.role === 'member' && draft.scope === 'selected_projects'
              ? draft.project_ids
              : [],
        }),
      }),
    onSuccess: async () => {
      setMemberDrafts({})
      await queryClient.invalidateQueries({ queryKey: ['members'] })
    },
  })
  const removeMember = useMutation({
    mutationFn: (userId: string) =>
      apiRequest<void>(`/v1/members/${encodeURIComponent(userId)}`, { method: 'DELETE' }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['members'] }),
  })
  const rotateWebhook = useMutation({
    mutationFn: () =>
      apiRequest<{ secret: string }>('/v1/webhook-secret', { method: 'POST' }),
    onSuccess: async (result) => {
      setOneTimeWebhook(result.secret)
      await queryClient.invalidateQueries({ queryKey: ['project', projectId, 'webhook-secret'] })
    },
  })

  return (
    <section className="space-y-6">
      <header>
        <p className="mb-2 text-sm font-medium text-blue-800">Organization administration</p>
        <h1 className="text-3xl font-semibold tracking-tight text-slate-950">Access & settings</h1>
        <p className="mt-2 text-sm text-slate-600">
          Organization admins manage provider credentials, project keys, members, and webhooks.
          Watchtower credits are not exposed here.
        </p>
      </header>
      {createKey.isError && <ApiErrorNotice error={createKey.error} />}
      {saveCredential.isError && <ApiErrorNotice error={saveCredential.error} />}
      {createProject.isError && <ApiErrorNotice error={createProject.error} />}
      {invite.isError && <ApiErrorNotice error={invite.error} />}
      {updateMember.isError && <ApiErrorNotice error={updateMember.error} />}
      {removeMember.isError && <ApiErrorNotice error={removeMember.error} />}

      {isAdmin && (
        <>
          <Card>
            <CardHeader>
              <CardTitle>Projects</CardTitle>
              <CardDescription>Archived projects remain available for historical reads.</CardDescription>
            </CardHeader>
            <CardContent className="space-y-3">
              <form
                className="flex flex-wrap gap-2"
                onSubmit={(event) => {
                  event.preventDefault()
                  if (projectName.trim()) createProject.mutate()
                }}
              >
                <Label className="sr-only" htmlFor="project-name">Project name</Label>
                <Input id="project-name" value={projectName} onChange={(e) => setProjectName(e.target.value)} placeholder="New project name" />
                <Button disabled={createProject.isPending}>Create project</Button>
              </form>
              {projectsQuery.data?.map((project) => (
                <div className="flex items-center justify-between border-t border-slate-100 pt-3" key={project.id}>
                  <span className="text-sm text-slate-800">{project.name}{project.deleted_at ? ' · archived' : ''}</span>
                  {!project.deleted_at && project.name !== 'Default' && (
                    <Button onClick={() => deleteProject.mutate(project.id)} variant="outline">Archive</Button>
                  )}
                </div>
              ))}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Members and invitations</CardTitle>
              <CardDescription>Invited members can be assigned a role and project scope.</CardDescription>
            </CardHeader>
            <CardContent className="space-y-3">
              <form
                className="space-y-3"
                onSubmit={(event) => {
                  event.preventDefault()
                  if (
                    inviteRole === 'admin' ||
                    inviteScope === 'all_projects' ||
                    inviteProjectIds.length > 0
                  ) {
                    invite.mutate()
                  }
                }}
              >
                <div className="flex flex-wrap gap-2">
                <Input aria-label="Invite email" type="email" required value={inviteEmail} onChange={(e) => setInviteEmail(e.target.value)} placeholder="teammate@example.com" />
                <select aria-label="Invitation role" className="h-10 rounded-md border border-input bg-background px-3 text-sm" value={inviteRole} onChange={(e) => setInviteRole(e.target.value as 'admin' | 'member')}>
                  <option value="member">Member</option>
                  <option value="admin">Admin</option>
                </select>
                  <Button
                    disabled={
                      invite.isPending ||
                      (inviteRole === 'member' &&
                        inviteScope === 'selected_projects' &&
                        inviteProjectIds.length === 0)
                    }
                  >
                    Invite
                  </Button>
                </div>
                {inviteRole === 'member' && (
                  <div className="space-y-2">
                    <Label htmlFor="invite-scope">Project access</Label>
                    <select
                      id="invite-scope"
                      className="h-10 rounded-md border border-input bg-background px-3 text-sm"
                      value={inviteScope}
                      onChange={(event) =>
                        setInviteScope(event.target.value as 'all_projects' | 'selected_projects')
                      }
                    >
                      <option value="all_projects">All active projects</option>
                      <option value="selected_projects">Selected projects</option>
                    </select>
                    {inviteScope === 'selected_projects' && (
                      <div className="grid gap-2 sm:grid-cols-2">
                        {projectsQuery.data
                          ?.filter((project) => !project.deleted_at)
                          .map((project) => (
                            <label className="flex items-center gap-2 text-sm" key={project.id}>
                              <input
                                type="checkbox"
                                checked={inviteProjectIds.includes(project.id)}
                                onChange={(event) =>
                                  setInviteProjectIds((current) =>
                                    event.target.checked
                                      ? [...current, project.id]
                                      : current.filter((id) => id !== project.id),
                                  )
                                }
                              />
                              {project.name}
                            </label>
                          ))}
                      </div>
                    )}
                    {inviteScope === 'selected_projects' && inviteProjectIds.length === 0 && (
                      <p className="text-sm text-red-700">Select at least one project.</p>
                    )}
                  </div>
                )}
              </form>
              {membersQuery.data?.map((member) => (
                <MemberAccessRow
                  key={member.user_id}
                  member={member}
                  projects={projectsQuery.data ?? []}
                  draft={memberDrafts[member.user_id] ?? member}
                  onChange={(draft) =>
                    setMemberDrafts((current) => ({ ...current, [member.user_id]: draft }))
                  }
                  onSave={(draft) => updateMember.mutate({ userId: member.user_id, draft })}
                  onRemove={() => {
                    if (window.confirm(`Remove ${member.user_id} from this organization?`)) {
                      removeMember.mutate(member.user_id)
                    }
                  }}
                  saving={updateMember.isPending || removeMember.isPending}
                />
              ))}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Project API keys</CardTitle>
              <CardDescription>Keys belong to the selected project and are shown once.</CardDescription>
            </CardHeader>
            <CardContent className="space-y-3">
              <Button disabled={createKey.isPending || !projectId} onClick={() => createKey.mutate()}>Create API key</Button>
              {oneTimeKey && <p className="break-all rounded bg-amber-50 p-3 text-sm">{oneTimeKey}</p>}
              {keysQuery.data?.map((key) => (
                <div className="flex items-center justify-between border-t border-slate-100 pt-3" key={key.id}>
                  <code className="text-sm">{key.key_prefix} · {key.revoked_at ? 'revoked' : 'active'}</code>
                  {!key.revoked_at && <Button onClick={() => revokeKey.mutate(key.id)} variant="outline">Revoke</Button>}
                </div>
              ))}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>BYOK provider credentials</CardTitle>
              <CardDescription>Provider keys are organization-level, encrypted, and never shown again.</CardDescription>
            </CardHeader>
            <CardContent className="space-y-3">
              <form className="flex flex-wrap gap-2" onSubmit={(event) => { event.preventDefault(); saveCredential.mutate() }}>
                <Label className="sr-only" htmlFor="provider">Provider</Label>
                <Input id="provider" value={provider} onChange={(e) => setProvider(e.target.value)} />
                <Label className="sr-only" htmlFor="provider-key">Provider key</Label>
                <Input id="provider-key" type="password" value={apiKey} onChange={(e) => setApiKey(e.target.value)} placeholder="Provider API key" />
                <Button disabled={saveCredential.isPending || !apiKey}>Save credential</Button>
              </form>
              {credentialsQuery.data?.map((credential) => (
                <div className="flex items-center justify-between border-t border-slate-100 pt-3" key={credential.id}>
                  <span className="text-sm">{credential.provider} · ••••{credential.key_last4}</span>
                  <Button onClick={() => revokeCredential.mutate(credential.id)} variant="outline">Revoke</Button>
                </div>
              ))}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>Project webhook signing secret</CardTitle>
              <CardDescription>Configure a signing secret before submitting callback URLs.</CardDescription>
            </CardHeader>
            <CardContent className="space-y-3">
              <p className="text-sm text-slate-600">
                {webhookQuery.data?.configured ? `Configured ·••••${webhookQuery.data.key_last4}` : 'Not configured'}
              </p>
              <Button onClick={() => rotateWebhook.mutate()}>Rotate secret</Button>
              {oneTimeWebhook && <p className="break-all rounded bg-amber-50 p-3 text-sm">{oneTimeWebhook}</p>}
            </CardContent>
          </Card>
        </>
      )}
      {!isAdmin && (
        <Card><CardContent className="pt-6 text-sm text-slate-600">Your member role can work with agents, tools, and runs in projects assigned to you. Organization settings are admin-only.</CardContent></Card>
      )}
    </section>
  )
}

function MemberAccessRow({
  member,
  projects,
  draft,
  onChange,
  onSave,
  onRemove,
  saving,
}: {
  member: Member
  projects: Project[]
  draft: MemberDraft
  onChange: (draft: MemberDraft) => void
  onSave: (draft: MemberDraft) => void
  onRemove: () => void
  saving: boolean
}) {
  const setRole = (role: MemberDraft['role']) =>
    onChange({
      ...draft,
      role,
      scope: role === 'admin' ? 'all_projects' : draft.scope,
      project_ids: role === 'admin' ? [] : draft.project_ids,
    })

  return (
    <div className="space-y-3 border-t border-slate-100 pt-3">
      <p className="break-all text-sm font-medium text-slate-800">{member.user_id}</p>
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="space-y-1 text-sm text-slate-600">
          Role
          <select
            aria-label={`Role for ${member.user_id}`}
            className="h-10 w-full rounded-md border border-input bg-background px-3 text-sm text-slate-900"
            value={draft.role}
            onChange={(event) => setRole(event.target.value as MemberDraft['role'])}
          >
            <option value="member">Member</option>
            <option value="admin">Admin</option>
          </select>
        </label>
        {draft.role === 'member' && (
          <label className="space-y-1 text-sm text-slate-600">
            Project access
            <select
              aria-label={`Project access for ${member.user_id}`}
              className="h-10 w-full rounded-md border border-input bg-background px-3 text-sm text-slate-900"
              value={draft.scope}
              onChange={(event) =>
                onChange({
                  ...draft,
                  scope: event.target.value as MemberDraft['scope'],
                  project_ids:
                    event.target.value === 'all_projects' ? [] : draft.project_ids,
                })
              }
            >
              <option value="all_projects">All active projects</option>
              <option value="selected_projects">Selected projects</option>
            </select>
          </label>
        )}
      </div>
      {draft.role === 'member' && draft.scope === 'selected_projects' && (
        <div className="grid gap-2 sm:grid-cols-2">
          {projects
            .filter((project) => !project.deleted_at)
            .map((project) => (
              <label className="flex items-center gap-2 text-sm" key={project.id}>
                <input
                  type="checkbox"
                  checked={draft.project_ids.includes(project.id)}
                  onChange={(event) =>
                    onChange({
                      ...draft,
                      project_ids: event.target.checked
                        ? [...draft.project_ids, project.id]
                        : draft.project_ids.filter((id) => id !== project.id),
                    })
                  }
                />
                {project.name}
              </label>
            ))}
          {draft.project_ids.length === 0 && (
            <p className="text-sm text-red-700">Select at least one project before saving.</p>
          )}
        </div>
      )}
      <div className="flex flex-wrap gap-2">
        <Button
          disabled={
            saving ||
            (draft.role === 'member' &&
              draft.scope === 'selected_projects' &&
              draft.project_ids.length === 0)
          }
          onClick={() => onSave(draft)}
        >
          Save access
        </Button>
        <Button disabled={saving} onClick={onRemove} variant="outline">
          Remove member
        </Button>
      </div>
    </div>
  )
}
