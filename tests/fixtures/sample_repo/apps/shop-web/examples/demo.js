// Outside the tsconfig `include`: the alias does not apply, the import is the published package.
import { Cart } from '@shop/cart';

export function demo() {
  return new Cart();
}
