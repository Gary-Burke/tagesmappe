// Initialize Stripe.js inside template script

initialize();

// Fetch Checkout Session and retrieve the client secret
async function initialize() {
    const priceId = document.getElementById('checkout').dataset.priceId; // HTML data-* attributes are converted from kebab-case to camelCase: data-price-id -> priceId

    const fetchClientSecret = async () => {
        const response = await fetch("/billing/", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ price_id: priceId }),
        });
        const { clientSecret } = await response.json();
        return clientSecret;
    };

    // Initialize Checkout
    const checkout = await stripe.createEmbeddedCheckoutPage({
        fetchClientSecret,
    });

    // Mount Checkout
    checkout.mount('#checkout');
}