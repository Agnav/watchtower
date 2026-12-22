import { useConnectionStore } from '@/stores/connection-store'

export type ApiErrorDetail = { field?: string; message?: string; code?: string }

export type ApiErrorBody = {
  error?: {
    code?: string
    message?: string
    details?: ApiErrorDetail[]
  }
}

export class ApiError extends Error {
  readonly status: number
  readonly code?: string
  readonly details?: ApiErrorDetail[]

  constructor(
    message: string,
    status: number,
    code?: string,
    details?: ApiErrorDetail[],
  ) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.details = details
  }
}

export async function apiRequest<T>(
  path: string,
  options: RequestInit = {},
  apiKey?: string,
): Promise<T> {
  const headers = new Headers(options.headers)
  const projectId = useConnectionStore.getState().selectedProjectId
  let resolvedPath = path
  if (projectId) {
    const projectBase = `/v1/projects/${encodeURIComponent(projectId)}`
    for (const route of ['/agents', '/tools', '/api-keys', '/webhook-secret', '/runs', '/usage']) {
      if (path === `/v1${route}` || path.startsWith(`/v1${route}/`) || path.startsWith(`/v1${route}?`)) {
        resolvedPath = `${projectBase}${path.slice(3)}`
        break
      }
    }
  }
  if (options.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  if (apiKey && apiKey !== 'session') {
    headers.set('Authorization', `Bearer ${apiKey}`)
  }

  let response: Response
  try {
    response = await fetch(resolvedPath, { ...options, headers, credentials: 'same-origin' })
  } catch {
    throw new ApiError('Could not reach Watchtower. Check that the API is running.', 0)
  }

  if (!response.ok) {
    const payload = (await response.json().catch(() => ({}))) as ApiErrorBody
    throw new ApiError(
      payload.error?.message ?? `Request failed with status ${response.status}.`,
      response.status,
      payload.error?.code,
      payload.error?.details,
    )
  }

  if (response.status === 204) {
    return undefined as T
  }
  return (await response.json()) as T
}
