/* jshint esversion: 11 */

document.addEventListener("DOMContentLoaded", function () {

    // seat_management includes template
    if (document.getElementById("seat_management")) {
        const cancelModal = new bootstrap.Modal(document.getElementById("cancel-modal"));
        const cancelForm = document.getElementById("cancel-form");

        if (cancelModal && cancelForm) {
            document.querySelectorAll(".remove-user").forEach(button => {
                button.addEventListener("click", function (e) {
                    e.preventDefault();
                    cancelForm.action = e.currentTarget.dataset.removeUrl;
                    cancelModal.show();
                });
            });
        }
    }

});