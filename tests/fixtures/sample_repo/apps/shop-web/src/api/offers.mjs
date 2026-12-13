import { cartTotal } from '../cart/total.js';
import { label } from '../cart/index.ts';
import { Cart } from '../cart/cart';

/** The best offer for a list of item prices. */
export function bestOffer(items) {
  const cart = new Cart();
  cart.add(items[0]);
  return label(cartTotal(items));
}
