/** Money helpers for the shop web frontend. */

export function formatPrice(cents: number): string;
export function formatPrice(cents: number, currency: string): string;
/**
 * Format a price in cents for display.
 * @param cents amount in cents
 */
export function formatPrice(cents: number, currency = 'EUR'): string {
  const units = (cents / 100).toFixed(2);
  return `${units} ${currency}`;
}

/** An amount of money in cents. */
export default class Money {
  constructor(public readonly cents: number) {}

  format(): string {
    return formatPrice(this.cents);
  }
}
