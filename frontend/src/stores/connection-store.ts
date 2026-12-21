import { create } from 'zustand'

type ConnectionState = {
  tenantApiKey: string | null
  connect: (apiKey: string) => void
  disconnect: () => void
}

export const useConnectionStore = create<ConnectionState>((set) => ({
  tenantApiKey: null,
  connect: (tenantApiKey) => set({ tenantApiKey }),
  disconnect: () => set({ tenantApiKey: null }),
}))
