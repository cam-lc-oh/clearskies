import axios from 'axios';
import { QueryClient } from '@tanstack/react-query';
import { createSyncStoragePersister } from '@tanstack/query-sync-storage-persister';

// One cache for every API request in the app: identical requests share a
// single fetch, recent results come back instantly, and the cache is saved
// to localStorage so return visits paint immediately and then refresh.
export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 60_000,
      gcTime: 6 * 60 * 60 * 1000,
      refetchOnWindowFocus: false,
      retry: 1,
    },
  },
});

const browserStorage = (): Storage | undefined => {
  try {
    const probe = '__camlc_probe__';
    window.localStorage.setItem(probe, probe);
    window.localStorage.removeItem(probe);
    return window.localStorage;
  } catch {
    return undefined; // private mode / blocked storage: run without persistence
  }
};

export const persister = createSyncStoragePersister({
  storage: typeof window !== 'undefined' ? browserStorage() : undefined,
  key: 'camlc-cache-v1',
  throttleTime: 2000,
});

export const PERSIST_MAX_AGE = 6 * 60 * 60 * 1000;

export const apiKey = (url: string, params?: Record<string, unknown>) =>
  [url, params ?? {}] as const;

const fetchJSON = async <T,>(url: string, params?: Record<string, unknown>): Promise<T> =>
  (await axios.get<T>(url, { params })).data;

/** Cached GET. Same shape as axios ({ data }) so call sites stay simple. */
export async function apiGet<T = any>(
  url: string,
  params?: Record<string, unknown>,
): Promise<{ data: T }> {
  const data = await queryClient.fetchQuery({
    queryKey: apiKey(url, params),
    queryFn: () => fetchJSON<T>(url, params),
    staleTime: 60_000,
  });
  return { data };
}

/** Start a request early (e.g. at boot) without waiting on it. */
export const prefetch = (url: string, params?: Record<string, unknown>) =>
  queryClient.prefetchQuery({
    queryKey: apiKey(url, params),
    queryFn: () => fetchJSON(url, params),
    staleTime: 60_000,
  });

export { fetchJSON };
