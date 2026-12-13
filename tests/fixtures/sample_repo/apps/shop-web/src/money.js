// Generated from money.ts. Do not edit.
export function formatPrice(cents, currency = 'EUR') {
  const units = (cents / 100).toFixed(2);
  return `${units} ${currency}`;
}

export default class Money {
  constructor(cents) {
    this.cents = cents;
  }

  format() {
    return formatPrice(this.cents);
  }
}
