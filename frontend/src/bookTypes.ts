// 0.53: book types (services/book_types.py). One type per book from the user's list (Admin -> Libraries ->
// Book types); the AI picks only from it. Shared by the panel, the editors and the Books filter.
import { useQuery } from "@tanstack/react-query";
import { api } from "./api";

export interface BookTypesInfo {
  types: { name: string; books: number }[];
  untyped: number;
  classify?: { waiting: number; job: string | null; ai: boolean };
  dump_classify?: { job: string | null }; // job dump_book_types (admins)
  books_changed?: number;
}

export function useBookTypes(enabled = true) {
  return useQuery({ queryKey: ["book-types"], queryFn: () => api.get<BookTypesInfo>("/book-types"), enabled, staleTime: 30_000 });
}

/** The list after moving one type up (-1) or down (+1); the same list when it cannot move. */
export function moved(names: string[], index: number, step: -1 | 1): string[] {
  const to = index + step;
  if (index < 0 || index >= names.length || to < 0 || to >= names.length) return names;
  const out = [...names];
  [out[index], out[to]] = [out[to], out[index]];
  return out;
}
