import { queryClient } from '@/lib/query-client'
import { useConnectionStore } from '@/stores/connection-store'

export async function connectTenant(apiKey: string) {
  await queryClient.cancelQueries({ queryKey: ['tenant'] })
  queryClient.removeQueries({ queryKey: ['tenant'] })
  useConnectionStore.getState().connect(apiKey.trim())
}

export async function disconnectTenant() {
  await queryClient.cancelQueries({ queryKey: ['tenant'] })
  queryClient.removeQueries({ queryKey: ['tenant'] })
  useConnectionStore.getState().disconnect()
}
