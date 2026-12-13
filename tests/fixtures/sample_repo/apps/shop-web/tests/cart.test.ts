import { describe, expect, it } from 'vitest';
import { Cart } from '@shop/cart/cart';

describe('Cart', () => {
  it('adds', () => {
    const cart = new Cart();
    cart.add(250);
    expect(cart.size).toBe(1);
  });
});
