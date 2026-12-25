import { QueryClient, hashKey } from '@tanstack/react-query'

export function workspaceQueries(organizationId) {
  return new QueryClient({
    defaultOptions: {
      queries: {
        // Keep prefix invalidation and existing queryKey indexes intact.
        queryKeyHashFn: key => hashKey([organizationId, ...key]),
        staleTime: 20000,
        retry: (count, error) => count < 1 && (!error.status || error.status >= 500),
        retryDelay: 2000,
      },
    },
  })
}
