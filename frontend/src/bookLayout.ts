// The e-book reader lays a chapter out in columns and measures the text to know how many pages it has (epub.js
// ``textWidth``: the box around everything in the chapter). A book's own CSS may put an element far outside the page
// on purpose, the usual way to hide a heading from the eye but not from screen readers ("position: absolute;
// left: -999em", as Standard Ebooks does on its imprint and colophon): that element then stretches the measured width
// to thousands of pixels, and the reader shows page after page of nothing. Such elements are found here and kept
// where they cost no page (pages/BookReader.tsx), still readable by screen readers.

export interface LayoutBox {
  /** left and right edge in the chapter's coordinates (px) */
  left: number;
  right: number;
  /** the element is taken out of the text flow (position absolute or fixed) */
  positioned: boolean;
}

/** The indexes of the positioned boxes that lie wholly outside the columns the flowing text fills (left of the first
 * column, or past the end of the text). A positioned box inside them (a drop cap, a caption laid over a picture)
 * stays. No flowing text: nothing is moved. */
export function offPageBoxes(boxes: LayoutBox[]): number[] {
  const flow = boxes.filter((b) => !b.positioned && b.right > b.left);
  if (!flow.length) return [];
  const start = Math.min(0, ...flow.map((b) => b.left));
  const end = Math.max(...flow.map((b) => b.right));
  const out: number[] = [];
  boxes.forEach((b, i) => {
    if (b.positioned && (b.right <= start || b.left >= end)) out.push(i);
  });
  return out;
}

/** Inline style of an element kept off the pages: hidden from the eye where it stands in the text (its static place:
 * a place of its own, such as the first column's left edge, could still widen the measured text by a page), still read
 * by screen readers (the usual "visually hidden" pattern), taking no room. */
export const KEPT_HIDDEN: Record<string, string> = {
  position: "absolute",
  left: "auto",
  top: "auto",
  right: "auto",
  bottom: "auto",
  width: "1px",
  height: "1px",
  margin: "0",
  padding: "0",
  border: "0",
  overflow: "hidden",
  "clip-path": "inset(50%)",
  "white-space": "nowrap",
};
