import { useQuery } from "@tanstack/react-query";
import { api, type AuthStatus } from "../api";
import { useUser } from "../App";
import { availability, type Availability, type Capability } from "../capabilities";
import { t } from "../i18n";

/** Whether an action that needs an optional service is shown, and switched off (capabilities.ts). Reads the
 * cached ``/auth/status`` (the app loads it anyway): no request of its own. */
export function useCapability(cap: Capability): Availability {
  const user = useUser();
  const { data } = useQuery({ queryKey: ["auth"], queryFn: () => api.get<AuthStatus>("/auth/status"), staleTime: 60_000 });
  return availability(cap, data, !!user?.is_admin, t);
}
