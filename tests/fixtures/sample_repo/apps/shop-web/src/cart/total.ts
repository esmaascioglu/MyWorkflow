/** Totals of a cart. */

export type Line = { cents: number; qty: number };

type Totaler = (items: number[]) => number;

/** Something that has a total price. */
export interface Priced {
  total(): number;
}

export enum Currency {
  EUR = 'EUR',
  USD = 'USD',
}

/** Sum the item prices of a cart. */
export const cartTotal = ((items: number[]) => {
  const sum = (a: number, b: number) => a + b;
  return items.reduce(sum, 0);
}) as Totaler;

/** A label for a total. */
export const label = (total: number): string => `total ${total}`;
