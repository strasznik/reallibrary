/** Which text file of an e-book an entry of its table of contents means. */

/** The address without "./" and "../" steps, percent signs decoded. */
function clean(path: string): string {
  const out: string[] = [];
  for (const step of path.split("/")) {
    if (step === "..") out.pop();
    else if (step && step !== ".") out.push(step);
  }
  const plain = out.join("/");
  try {
    return decodeURIComponent(plain);
  } catch {
    return plain; // a "%" that stands for itself
  }
}

/**
 * The entry's address as the reader takes it: one of `files` (the book's text files, relative to its package file),
 * with the entry's "#place". An entry is written relative to the contents file, which may lie in another folder
 * (`contents`: its address); some books write it as if it lay next to the package file, so that is tried too, and then
 * the only file of that name. Null: nothing in the book fits.
 */
export function chapterAddress(entry: string, contents: string, files: string[]): string | null {
  const [path, place] = entry.split(/#(.*)/s, 2);
  const folder = contents.includes("/") ? contents.slice(0, contents.lastIndexOf("/") + 1) : "";
  const wanted = path ? [clean(folder + path), clean(path)] : [clean(contents)];
  const names = files.map(clean);
  let found = -1;
  for (const w of wanted) if (found < 0) found = names.indexOf(w);
  if (found < 0) {
    const like = names.flatMap((n, i) => (n.endsWith(`/${wanted.at(-1)}`) ? [i] : []));
    if (like.length === 1) found = like[0];
  }
  return found < 0 ? null : files[found] + (place ? `#${place}` : "");
}
