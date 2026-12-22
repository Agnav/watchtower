import { useState, type ReactNode } from 'react'
import {
  Activity,
  ArrowUpRight,
  Bot,
  Boxes,
  ChartNoAxesCombined,
  KeyRound,
  Orbit,
  Play,
  Settings2,
} from 'lucide-react'

import { StatusIndicator } from '@/features/status/status-indicator'

export type ConsolePage = 'runs' | 'agents' | 'usage' | 'tools' | 'access'

const navigation: Array<{ id: ConsolePage; label: string; icon: typeof Play }> = [
  { id: 'runs', label: 'Runs', icon: Play },
  { id: 'agents', label: 'Agents', icon: Bot },
  { id: 'usage', label: 'Usage', icon: ChartNoAxesCombined },
  { id: 'tools', label: 'Tools', icon: Boxes },
  { id: 'access', label: 'Access', icon: KeyRound },
]

export function AppShell({
  children,
  projects,
  selectedProjectId,
  role,
  onProjectChange,
  onLogout,
}: {
  children: (page: ConsolePage, navigate: (nextPage: ConsolePage) => void) => ReactNode
  projects: Array<{ id: string; name: string }>
  selectedProjectId: string
  role: 'admin' | 'member'
  onProjectChange: (projectId: string) => void
  onLogout: () => void
}) {
  const [page, setPage] = useState<ConsolePage>('runs')

  return (
    <div className="min-h-screen bg-[#f1f3f5] text-[#212b36]">
      <aside className="fixed inset-y-0 left-0 hidden w-64 flex-col border-r border-slate-200 bg-white lg:flex">
        <div className="flex h-[76px] items-center gap-3 border-b border-slate-200 px-6">
          <span className="flex size-9 items-center justify-center rounded-xl bg-blue-700 text-white">
            <Orbit aria-hidden="true" className="size-5" />
          </span>
          <div>
            <p className="font-semibold tracking-tight">Watchtower</p>
              <p className="text-xs text-slate-500">Organization workspace</p>
          </div>
        </div>
        <nav aria-label="Main navigation" className="flex-1 space-y-1 px-3 py-6">
          <p className="mb-3 px-3 text-xs font-medium text-slate-500">Workspace</p>
          {navigation.map(({ id, label, icon: Icon }) => (
            <button
              aria-current={page === id ? 'page' : undefined}
              className={`flex w-full items-center gap-3 rounded-lg px-3 py-2.5 text-left text-sm font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-700 ${
                page === id
                  ? 'bg-blue-50 text-blue-800'
                  : 'text-slate-600 hover:bg-slate-100 hover:text-slate-950'
              }`}
              key={id}
              onClick={() => setPage(id)}
              type="button"
            >
              <Icon aria-hidden="true" className="size-4" />
              {label}
            </button>
          ))}
        </nav>
        <div className="border-t border-slate-200 p-4">
          <div className="rounded-lg bg-slate-50 p-3">
            <p className="flex items-center gap-2 text-xs font-medium text-slate-800">
              <Activity aria-hidden="true" className="size-3.5 text-blue-700" />
              Local reliability demo
            </p>
            <p className="mt-1 text-xs leading-relaxed text-slate-500">
              Postgres-backed runs with Redis wake-ups.
            </p>
          </div>
        </div>
      </aside>

      <div className="lg:pl-64">
        <header className="sticky top-0 z-10 flex min-h-[76px] flex-wrap items-center justify-between gap-3 border-b border-slate-200 bg-white/95 px-4 py-3 backdrop-blur sm:px-8">
          <div className="flex items-center gap-3 lg:hidden">
            <Orbit aria-hidden="true" className="size-5 text-blue-700" />
            <span className="font-semibold">Watchtower</span>
          </div>
          <div className="hidden lg:block">
            <p className="text-sm font-medium text-slate-900">Watchtower workspace</p>
            <p className="mt-0.5 text-xs text-slate-500">Signed in as {role}</p>
          </div>
          <div className="flex items-center gap-4">
            <StatusIndicator />
            <label className="flex items-center gap-2 text-xs text-slate-600">
              Project
              <select
                aria-label="Current project"
                className="h-9 rounded-md border border-slate-200 bg-white px-2 text-sm text-slate-900"
                onChange={(event) => onProjectChange(event.target.value)}
                value={selectedProjectId}
              >
                {projects.map((project) => (
                  <option key={project.id} value={project.id}>
                    {project.name}
                  </option>
                ))}
              </select>
            </label>
            <button
              className="rounded-md border border-slate-200 px-3 py-2 text-xs font-medium hover:bg-slate-50"
              onClick={onLogout}
              type="button"
            >
              Sign out
            </button>
          </div>
          <nav aria-label="Mobile navigation" className="flex w-full gap-1 lg:hidden">
            {navigation.map(({ id, label, icon: Icon }) => (
              <button
                aria-current={page === id ? 'page' : undefined}
                className={`flex flex-1 items-center justify-center gap-2 rounded-md px-3 py-2 text-sm ${
                  page === id ? 'bg-blue-50 font-medium text-blue-800' : 'text-slate-600'
                }`}
                key={id}
                onClick={() => setPage(id)}
                type="button"
              >
                <Icon aria-hidden="true" className="size-4" />
                {label}
              </button>
            ))}
          </nav>
        </header>

        <main className="mx-auto max-w-[1440px] px-4 py-8 sm:px-8 lg:px-10">
          {children(page, setPage)}
        </main>

        <footer className="mx-auto flex max-w-[1440px] flex-wrap items-center justify-between gap-3 border-t border-slate-200 px-4 py-5 text-xs text-slate-500 sm:px-8 lg:px-10">
            <span>Watchtower · organization workspace</span>
          <span className="flex items-center gap-1.5">
            <Settings2 aria-hidden="true" className="size-3.5" />
            WorkOS session
          </span>
          <a
            className="hidden items-center gap-1 hover:text-slate-900 sm:flex"
            href="https://github.com/Agnav/watchtower"
            rel="noreferrer"
            target="_blank"
          >
            Project repository <ArrowUpRight aria-hidden="true" className="size-3.5" />
          </a>
        </footer>
      </div>
    </div>
  )
}
