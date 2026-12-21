import { QueryClientProvider } from '@tanstack/react-query'
import { AppShell } from '@/components/app-shell'
import { AccessPage } from '@/features/access/access-page'
import { AgentsPage } from '@/features/agents/agents-page'
import { RunsPage } from '@/features/runs/runs-page'
import { ToolsPage } from '@/features/tools/tools-page'
import { UsagePage } from '@/features/usage/usage-page'
import { queryClient } from '@/lib/query-client'

function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <AppShell>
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
    </QueryClientProvider>
  )
}

export default App
