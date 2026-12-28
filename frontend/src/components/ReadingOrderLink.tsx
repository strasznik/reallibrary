import { useQuery } from "@tanstack/react-query";
import { ListOrdered } from "lucide-react";
import { Link } from "react-router";
import { api, type ReadingOrderOffer } from "../api";
import { t } from "../i18n";
import { orderLink } from "../readingOrder";

/** "Reading order: Example Hero", when ``name`` is that of a character, a team or a title with comics to read
 *  (GET /plans/published/offer). Nothing otherwise. */
export default function ReadingOrderLink({ name, className = "btn" }: { name: string; className?: string }) {
  const asked = name.trim();
  const { data } = useQuery({
    queryKey: ["reading-order-offer", asked.toLowerCase()],
    queryFn: () => api.get<ReadingOrderOffer>(`/plans/published/offer?${new URLSearchParams({ name: asked })}`),
    enabled: !!asked && asked.length <= 120,
    staleTime: 5 * 60_000,
  });
  if (!asked || !data?.kinds.length) return null;
  return (
    <>
      {data.kinds.map((k) => (
        <Link key={k.kind} className={className} to={orderLink(data.name, k.kind)} data-testid="reading-order-link"
              title={t("Every comic of {name} by when its stories were first published, writer by writer", { name: data.name })}>
          <ListOrdered size={16} /> {data.kinds.length > 1 && k.kind === "manga" ? t("Reading order: {name} (manga)", { name: data.name }) : t("Reading order: {name}", { name: data.name })}{" "}
          <span className="muted">{k.count}</span>
        </Link>
      ))}
    </>
  );
}
