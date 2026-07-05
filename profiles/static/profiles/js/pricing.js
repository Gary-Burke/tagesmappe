/* jshint esversion: 11 */
// profiles/pricing.js
document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll(".card-body button[data-action]").forEach(button => {
        button.addEventListener("click", function (e) {
            e.preventDefault();
            const planKey = e.currentTarget.closest(".card").id;
            const action = e.currentTarget.dataset.action;

            if (action === "change") {
                document.getElementById("change-plan-key").value = planKey;
                document.getElementById("change-plan-form").submit();
                return;
            }

            // Unchanged: same redirect-to-checkout behaviour as before
            const params = new URLSearchParams({
                subscription_plan: planKey,
            });
            window.location.href = `/billing/?${params.toString()}`;
        });
    });
});