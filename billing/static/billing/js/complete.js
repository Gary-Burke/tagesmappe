async function checkStatus() {
    // Check session status
    const session = await fetch(`/session_status?session_id=${session_id}`)

    if (session.status == 'open') {
        // Mount Checkout
        checkout.mount('#checkout');

    } else if (session.status == 'complete') {
        // Show success page
        // Optionally use session.payment_status or session.customer_email
        // to customize the success page
        window.location.href = session.return_url;
        document.getElementById("customer-email").textContent = session.status;
    }

    console.log(session.status);
}