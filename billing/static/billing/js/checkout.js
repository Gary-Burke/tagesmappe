/* jshint esversion: 11 */
// billing/checkout.js
function getCookie(name) {
    const value = `; ${document.cookie}`;
    const parts = value.split(`; ${name}=`);
    if (parts.length === 2) return parts.pop().split(';').shift();
}

document.addEventListener("DOMContentLoaded", function () {
    initialize();

    async function initialize() {
        const checkoutElement = document.getElementById('checkout');
        const priceId = checkoutElement.dataset.priceId;
        const fetchClientSecret = async () => {
            try {
                const response = await fetch("/billing/", {
                    method: "POST",
                    headers: {
                        "Content-Type": "application/json",
                        "X-CSRFToken": getCookie("csrftoken"),
                    },
                    body: JSON.stringify({ price_id: priceId }),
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
                // Translated in checkout.html, in the user's language
                const message = document.createElement('p');
                message.className = 'text-danger';
                message.textContent = checkoutElement.dataset.errorMessage;
                checkoutElement.replaceChildren(message);
                throw error;
            }
        };

        const checkout = await stripe.createEmbeddedCheckoutPage({
            fetchClientSecret,
        });
        checkout.mount('#checkout');
    }
});