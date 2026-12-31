import { useQuery, keepPreviousData } from '@tanstack/react-query';
import { API } from '@/config/api';
import { apiKey, fetchJSON } from '@/lib/queryClient';

export const useSensors = () => {
  return useQuery({
    queryKey: apiKey(API.sensors),
    queryFn: () => fetchJSON<any[]>(API.sensors),
    refetchInterval: 60000,
    staleTime: 30000,
  });
};

export const useHourlyData = (sensorId?: string, metric?: string) => {
  const params = { sensor_id: sensorId, metric: metric || 'pm2.5' };
  return useQuery({
    queryKey: apiKey(API.hourly, params),
    queryFn: () => fetchJSON<any[]>(API.hourly, params),
    enabled: !!sensorId,
    refetchInterval: 60000,
    staleTime: 30000,
    placeholderData: keepPreviousData,
  });
};
