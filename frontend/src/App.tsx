import { QueryClientProvider } from '@tanstack/react-query'
import { AppShell, type ConsolePage } from '@/components/app-shell'
import { AccessPage } from '@/features/access/access-page'
import { ToolsPage } from '@/features/tools/tools-page'
import { queryClient } from '@/lib/query-client'

function PagePlaceholder({ page }: { page: ConsolePage }) {
  const copy = {
    runs: ['Run a workflow', 'Submit a request and follow each run to a final result.'],
    tools: ['Client tools', 'Register HTTP tools that a run is allowed to call.'],
    access: ['Tenant access', 'Connect a tenant key or provision a new tenant.'],
  } satisfies Record<ConsolePage, [string, string]>
  const [title, description] = copy[page]

  return (
    <section className="max-w-3xl">
      <p className="mb-2 text-sm font-medium text-blue-800">Watchtower M1</p>
      <h1 className="text-3xl font-semibold tracking-tight text-slate-950">{title}</h1>
      <p className="mt-2 max-w-xl text-sm leading-relaxed text-slate-600">{description}</p>
      <div className="mt-8 rounded-xl border border-dashed border-slate-300 bg-white/70 p-6 text-sm text-slate-600">
        The {page} workflow is being prepared.
      </div>
    </section>
  )
}

function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <AppShell>
        {(page, navigate) =>
          page === 'access' ? (
            <AccessPage />
          ) : page === 'tools' ? (
            <ToolsPage navigate={navigate} />
          ) : (
            <PagePlaceholder page={page} />
          )
        }
      </AppShell>
    </QueryClientProvider>
  )
}

export default App
