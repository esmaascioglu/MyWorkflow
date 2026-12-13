import { BaseCart } from './base';
import { cartTotal, Priced } from './total';
import type { Line } from './total';

/** A shopping cart in the browser. */
export class Cart extends BaseCart implements Priced {
  private lines: Line[] = [];

  add(cents: number): void {
    this.items.push(cents);
    this.#log('add');
  }

  total(): number {
    const sum = cartTotal(this.items);
    super.reset();
    this.add(sum);
    return sum;
  }

  #log(message: string): void {
    console.log(message);
  }

  handle = () => {
    this.add(1);
  };

  get size(): number {
    return this.items.length;
  }

  set size(value: number) {
    this.items.length = value;
  }
}
