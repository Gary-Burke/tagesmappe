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
        const priceId = document.getElementById('checkout').dataset.priceId;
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
                document.getElementById('checkout').innerHTML =
                    `<p class="text-danger">Es ist ein Fehler aufgetreten. Bitte versuche es erneut oder wende dich an den Support.</p>`;
                throw error;
            }
        };

        const checkout = await stripe.createEmbeddedCheckoutPage({
            fetchClientSecret,
        });
        checkout.mount('#checkout');
    }
});