import { describe, expect, it } from 'vitest';
import { Cart } from '@shop/cart/cart';
import { choose } from '../src/hooks';

function filled(): Cart {
  const cart = new Cart();
  cart.add(100);
  return cart;
}

describe('Cart', () => {
  it('adds', () => {
    const cart = new Cart();
    cart.add(250);
    expect(cart.size).toBe(1);
    expect(choose((c) => c.size)).toBe(0);
  });

  it('starts empty', () => {
    function count(cart: Cart): number {
      return cart.size;
    }
    expect(count(new Cart())).toBe(0);
  });

  it('starts empty again', () => {
    function count(cart: Cart): number {
      return cart.size;
    }
    expect(count(new Cart())).toBe(0);
  });
});
