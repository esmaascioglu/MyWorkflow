// Offer client in CommonJS.
const { formatPrice } = require('../money');

/** Fetch an offer and format its price. */
function fetchOffer(id) {
  const cents = id * 100;
  return formatPrice(cents);
}

module.exports = { fetchOffer };
