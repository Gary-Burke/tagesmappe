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

                document.getElementById("change-plan-key").value = planKey;
                changeForm.action = actionUrl;
                changeModal.show();
            } else {
                const params = new URLSearchParams({
                    subscription_plan: planKey,
                });
                window.location.href = `/billing/?${params.toString()}`;
            }

        });
    });
});