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

    

});