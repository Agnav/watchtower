import { create } from 'zustand'

let connectionSequence = 0

type ConnectionState = {
  tenantApiKey: string | null
  connectionId: string | null
  connect: (apiKey: string) => void
  disconnect: () => void
}

export const useConnectionStore = create<ConnectionState>((set) => ({
  tenantApiKey: null,
  connectionId: null,
  connect: (apiKey) => {
    connectionSequence += 1
    set({ tenantApiKey: apiKey, connectionId: String(connectionSequence) })
  },
  disconnect: () => set({ tenantApiKey: null, connectionId: null }),
}))
