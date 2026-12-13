/** Sales report of the shop, TypeScript side. */

/** Sum the rows into one report. */
export function buildReport(rows: number[]): { total: number; count: number } {
  return { total: rows.reduce((a, b) => a + b, 0), count: rows.length };
}
