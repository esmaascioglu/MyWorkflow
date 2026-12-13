import { Cart } from '@shop/cart';
import { Badge } from './Badge.jsx';

/**
 * The cart summary shown in the header.
 * @returns the summary element
 */
export function CartView({ cart }: { cart: Cart }) {
  return (
    <div className="cart">
      <Badge count={cart.size} />
    </div>
  );
}
