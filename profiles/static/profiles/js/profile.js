/* jshint esversion: 11 */
// profiles/profile.js
document.addEventListener("DOMContentLoaded", function () {
    
    document.querySelectorAll(".card-body button").forEach(button => {
        button.addEventListener("click", function (e) {
            e.preventDefault();
            const subscriptionPlan = e.currentTarget.closest(".card").id;
            const params = new URLSearchParams({
                subscription_plan: subscriptionPlan,
            });                   
            window.location.href = `/billing/?${params.toString()}`;
        });
    });

});