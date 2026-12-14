import { Cart } from './cart/cart';

/** An accessor with overloads written as call signatures. */
export type UseCart = {
  (): Cart
  <U>(select: (cart: Cart) => U): U
};

/** Pick a value from a new cart. */
export function pick<U>(select: (cart: Cart) => U): U {
  return select(new Cart());
}

/** The same picker under a second name. */
export const choose = pick as typeof pick;
