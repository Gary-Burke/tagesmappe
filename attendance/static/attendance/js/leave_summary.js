// attendance/leave_summary.js
/* jshint esversion: 11 */
document.addEventListener("DOMContentLoaded", function () {
    const cancelModal = new bootstrap.Modal(document.getElementById("cancel-modal"));
    const cancelForm = document.getElementById("cancel-form");

    document.querySelectorAll(".leave-cancel").forEach(button => {
        button.addEventListener("click", function (e) {
            e.preventDefault();
            cancelForm.action = e.currentTarget.dataset.cancelUrl;
            cancelModal.show();
        });
    });

    const fadeElements = document.querySelectorAll(".fade-element");
    const filterIcon = document.getElementById("filter-icon");

    filterIcon.addEventListener("click", () => {
        fadeElements.forEach(element => {
            element.classList.toggle("show");
        });

    });

    // Change colour of Leave Remaining based on values
    document.querySelectorAll("[data-id='remaining-days']").forEach(element => {
        let remainingDays = element.innerHTML;
        remainingDays = remainingDays.replace(",", ".");
        remainingDays = Number(remainingDays);

        if (remainingDays < 0) {
            element.classList.add("text-danger", "fw-semibold");
        } else if (remainingDays > 0) {
            element.classList.add("text-success", "fw-semibold");
        }
        
    });

});