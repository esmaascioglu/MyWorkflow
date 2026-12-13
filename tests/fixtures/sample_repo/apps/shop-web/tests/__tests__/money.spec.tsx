import { render } from '@testing-library/react';
import { formatPrice } from '../../src/money';
import { CartView } from '../../src/ui/CartView';

test('formats', () => {
  expect(formatPrice(250)).toBe('2.50 EUR');
  render(<CartView cart={null} />);
});
