/** Base of every cart. */
export abstract class BaseCart {
  protected items: number[] = [];

  /** Empty the cart. */
  reset(): void {
    this.items = [];
  }
}

/** A label for a number of items. */
export function label(count: number): string {
  return `${count} items`;
}
