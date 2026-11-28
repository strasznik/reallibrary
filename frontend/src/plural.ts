/** 0.46: Polish counts need two forms past 1 ("2 komiksy", "5 komiksów"); a Polish entry may hold them as
 *  "few|many". English has one text, so it never holds "|".
 *  an entry may also hold all three forms "one|few|many" ("1 plik|2 pliki|5 plików"), so a
 *  key read through plain t() with a count (also from pages that do not use tn) is right for 1 as well. */
export function pickForm(text: string, n: number): string {
  const forms = text.split("|");
  if (forms.length < 2) return forms[0];
  const few = n % 10 >= 2 && n % 10 <= 4 && (n % 100 < 12 || n % 100 > 14);
  if (forms.length >= 3) return n === 1 ? forms[0] : few ? forms[1] : forms[2];
  return few ? forms[0] : forms[1];
}
