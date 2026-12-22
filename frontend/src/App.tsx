import { useEffect } from 'react'
import { QueryClientProvider, useQuery, useQueryClient } from '@tanstack/react-query'

import { AppShell } from '@/components/app-shell'
import { AccessPage } from '@/features/access/access-page'
import { AgentsPage } from '@/features/agents/agents-page'
import { RunsPage } from '@/features/runs/runs-page'
import { ToolsPage } from '@/features/tools/tools-page'
import { UsagePage } from '@/features/usage/usage-page'
import { ApiError } from '@/lib/api/client'
import { apiRequest } from '@/lib/api/client'
import { queryClient } from '@/lib/query-client'
import { useConnectionStore } from '@/stores/connection-store'

type MeResponse = {
  tenant_id: string
  organization_name: string
  user_id: string
  role: 'admin' | 'member'
  accessible_project_ids: string[]
  projects: Array<{ id: string; name: string }>
}

function SignIn() {
  return (
    <main className="flex min-h-screen items-center justify-center bg-slate-50 px-5">
      <section className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-8 shadow-sm">
        <p className="text-sm font-semibold text-blue-700">Watchtower</p>
        <h1 className="mt-5 text-3xl font-semibold tracking-tight text-slate-950">
          Sign in to your workspace
        </h1>
        <p className="mt-3 text-sm leading-6 text-slate-600">
          Continue securely with WorkOS AuthKit. New users will get an organization and a Default
          project automatically.
        </p>
        <a
          className="mt-7 inline-flex h-11 w-full items-center justify-center rounded-lg bg-blue-700 px-4 text-sm font-medium text-white hover:bg-blue-800"
          href="/auth/login"
        >
          Continue with WorkOS
        </a>
      </section>
    </main>
  )
}

function AuthenticatedApp() {
  const queryClientInstance = useQueryClient()
  const connect = useConnectionStore((state) => state.connect)
  const setSelectedProjectId = useConnectionStore((state) => state.setSelectedProjectId)
  const selectedProjectId = useConnectionStore((state) => state.selectedProjectId)
  const disconnect = useConnectionStore((state) => state.disconnect)
  const meQuery = useQuery({
    queryKey: ['me'],
    queryFn: ({ signal }) => apiRequest<MeResponse>('/v1/me', { signal }),
    retry: false,
  })

  useEffect(() => {
    if (!meQuery.data) return
    connect('session')
    if (
      !selectedProjectId ||
      !meQuery.data.projects.some((project) => project.id === selectedProjectId)
    ) {
      setSelectedProjectId(meQuery.data.projects[0]?.id ?? '')
    }
  }, [connect, meQuery.data, selectedProjectId, setSelectedProjectId])

  if (meQuery.isPending) {
    return <main className="p-10 text-sm text-slate-600">Checking your Watchtower session…</main>
  }
  if (meQuery.error instanceof ApiError && meQuery.error.status === 401) return <SignIn />
  if (meQuery.isError || !meQuery.data) {
    return <main className="p-10 text-sm text-red-700">Could not load your organization.</main>
  }

  const selectProject = (projectId: string) => {
    setSelectedProjectId(projectId)
    queryClientInstance.clear()
  }
  const logout = () => {
    disconnect()
    queryClientInstance.clear()
    const form = document.createElement('form')
    form.method = 'POST'
    form.action = '/auth/logout'
    document.body.append(form)
    form.submit()
  }

  return (
    <AppShell
      onLogout={logout}
      onProjectChange={selectProject}
      projects={meQuery.data.projects}
      role={meQuery.data.role}
      selectedProjectId={selectedProjectId ?? ''}
    >
      {(page, navigate) =>
        page === 'access' ? (
          <AccessPage />
        ) : page === 'agents' ? (
          <AgentsPage navigate={navigate} />
        ) : page === 'runs' ? (
          <RunsPage navigate={navigate} />
        ) : page === 'tools' ? (
          <ToolsPage navigate={navigate} />
        ) : page === 'usage' ? (
          <UsagePage navigate={navigate} />
        ) : null
      }
    </AppShell>
  )
}

function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <AuthenticatedApp />
    </QueryClientProvider>
  )
}

export default App
