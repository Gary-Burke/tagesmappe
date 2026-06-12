/* jshint esversion: 11 */

document.addEventListener("DOMContentLoaded", function () {

    // Define in template checkout script instead of here: const stripe = Stripe('pk_test...')

    initialize();

    function getCookie(name) {
        const value = `; ${document.cookie}`;
        const parts = value.split(`; ${name}=`);
        if (parts.length === 2) return parts.pop().split(';').shift();
    }

    // Fetch Checkout Session and retrieve the client secret
    async function initialize() {
        const priceId = document.getElementById('checkout').dataset.priceId;

        const fetchClientSecret = async () => {
            try {
                const response = await fetch("/billing/", {
                    method: "POST",
                    headers: {
                        "Content-Type": "application/json",
                        "X-CSRFToken": getCookie("csrftoken"),
                    },
                    body: JSON.stringify({
                        price_id: priceId
                    }),
                });

                if (!response.ok) {
                    throw new Error(`Server error: ${response.status}`);
                }

                const data = await response.json();

                if (!data.clientSecret) {
                    throw new Error("No client secret returned.");
                }

                return data.clientSecret;

            } catch (error) {
                console.error("Checkout initialisation failed:", error);
                document.getElementById('checkout').innerHTML =
                    `<p class="text-danger">Something went wrong. Please try again or contact support.</p>`;
                throw error; // re-throw so Stripe knows fetchClientSecret failed
            }
        };

        // Initialize Checkout
        const checkout = await stripe.createEmbeddedCheckoutPage({
            fetchClientSecret,
        });

        // Mount Checkout
        checkout.mount('#checkout');
    }


});