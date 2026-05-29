// Initialize Stripe.js inside template script

initialize();

// Fetch Checkout Session and retrieve the client secret
async function initialize() {
    const fetchClientSecret = async () => {
        const response = await fetch("/billing/", {
            method: "POST",
        });
        const {
            clientSecret
        } = await response.json();
        return clientSecret;
    };

    // Initialize Checkout
    const checkout = await stripe.createEmbeddedCheckoutPage({
        fetchClientSecret,
    });

    // Mount Checkout
    checkout.mount('#checkout');
}