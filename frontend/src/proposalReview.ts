/**
 * What the admin did in a review of proposals and has not sent yet: the rows unticked, the texts written over a proposal
 * (`drafts`) and the words for the AI. It belongs to the page, not to the dialog: closing the dialog, a refused request
 * or applying other rows keeps it. A row that is sent takes its text along. Tests: scripts/test-proposal-review.mjs
 */
export interface ReviewWork<Draft> {
  unticked: number[];
  drafts: Record<number, Draft>;
  instructions: Record<number, string>;
}

/** a row that was chosen and not written */
export interface Refused {
  id: number;
  reason: string;
}

export const newWork = <Draft>(): ReviewWork<Draft> => ({ unticked: [], drafts: {}, instructions: {} });

export function toggled<Draft>(work: ReviewWork<Draft>, id: number): ReviewWork<Draft> {
  return { ...work, unticked: work.unticked.includes(id) ? work.unticked.filter((x) => x !== id) : [...work.unticked, id] };
}

/** The ticked rows; everything a job found is ticked until the user unticks it. */
export function ticked<Row extends { id: number }>(rows: Row[], work: ReviewWork<unknown>): number[] {
  return rows.filter((r) => !work.unticked.includes(r.id)).map((r) => r.id);
}

/** After `sent` were applied or rejected: only what belongs to them is done with. */
export function afterSent<Draft>(work: ReviewWork<Draft>, sent: number[]): ReviewWork<Draft> {
  const gone = new Set(sent);
  const rest = <V>(all: Record<number, V>) => Object.fromEntries(Object.entries(all).filter(([id]) => !gone.has(Number(id)))) as Record<number, V>;
  return { unticked: work.unticked.filter((id) => !gone.has(id)), drafts: rest(work.drafts), instructions: rest(work.instructions) };
}
