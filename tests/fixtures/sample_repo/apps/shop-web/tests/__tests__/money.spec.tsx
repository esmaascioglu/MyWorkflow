import { render } from '@testing-library/react';
import { formatPrice } from '../../src/money';
import { CartView } from '../../src/ui/CartView';
import { Cart, price } from '../../src/index';

test('formats', () => {
  expect(formatPrice(250)).toBe('2.50 EUR');
  expect(price(100)).toBe(new Cart().size);
  render(<CartView cart={null} />);
});
