/* jshint esversion: 11 */
// profiles/pricing.js
document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll(".card-body button[data-action]").forEach(button => {
        button.addEventListener("click", function (e) {
            e.preventDefault();
            const planKey = e.currentTarget.closest(".card").id;
            const action = e.currentTarget.dataset.action;

            if (action === "change") {
                // Change Plan Modal
                const actionUrl = e.currentTarget.dataset.actionUrl;
                const changeModal = new bootstrap.Modal(document.getElementById("change-modal"));
                const changeForm = document.getElementById("change-form");
                const account = e.currentTarget.dataset.account;

                if (account === "cancelled") {
                    document.querySelector("#change-modal .modal-title").textContent = "Abo reaktivieren";
                    document.getElementById("modal-subheading").textContent = "Möchten Sie Ihre Abo reaktivieren?";
                    document.getElementById("modal-text").textContent = "Ihr Abonnement wird wieder aktiviert und Ihr Konto entsprechend belastet.";
                    document.querySelector("#change-form button").textContent = "Abo reaktivieren";
                } else {
                    document.querySelector("#change-modal .modal-title").textContent = "Plan wechseln?";
                    document.getElementById("modal-subheading").textContent = "Möchten Sie wirklich Ihr Plan wechseln?";
                    document.getElementById("modal-text").textContent = "Etwaige Gutschriften oder zusätzliche Kosten werden auf Ihrer nächsten Rechnung berücksichtigt.";
                    document.querySelector("#change-form button").textContent = "Plan wechseln";
                }

                // Downgrade to fewer admin places: all admins become staff
                document.getElementById("modal-admin-warning").classList.toggle(
                    "d-none", e.currentTarget.dataset.resetsAdmins !== "true");

                document.getElementById("change-plan-key").value = planKey;
                changeForm.action = actionUrl;
                changeModal.show();
            } else if (action === "trial") {
                window.location.href = "/accounts/signup/";
            } else {
                const params = new URLSearchParams({
                    subscription_plan: planKey,
                });
                window.location.href = `/billing/?${params.toString()}`;
            }

        });
    });
});