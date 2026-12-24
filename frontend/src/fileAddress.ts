/**
 * Addresses of an item's file, pages and thumbnails. Each names the version of the file (api/common.py file_version):
 * the browser keeps pages for a day, and after "Replace file" it must not show the old ones, or a mix of both.
 */
interface FileOf {
  id: number;
  /** left out by details stored with a download of an older version */
  file_version?: string;
}
const version = (c: FileOf) => encodeURIComponent(c.file_version ?? "");

export const fileUrl = (c: FileOf) => `/api/comics/${c.id}/file?v=${version(c)}`;
export const pageUrl = (c: FileOf, n: number, w: number) => `/api/comics/${c.id}/pages/${n}?w=${w}&v=${version(c)}`;
export const thumbUrl = (c: FileOf, n: number, w: number) => `/api/comics/${c.id}/thumbs/${n}?w=${w}&v=${version(c)}`;
