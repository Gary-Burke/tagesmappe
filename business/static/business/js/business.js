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

        // Only on plans with admins
        const promoteModalElement = document.getElementById("promote-modal");
        if (promoteModalElement) {
            const promoteModal = new bootstrap.Modal(promoteModalElement);
            const promoteForm = document.getElementById("promote-form");
            const promoteName = document.getElementById("promote-name");

            document.querySelectorAll(".promote-user").forEach(button => {
                button.addEventListener("click", function (e) {
                    promoteForm.action = e.currentTarget.dataset.promoteUrl;
                    promoteName.textContent = e.currentTarget.dataset.promoteName;
                    promoteForm.reset();
                    promoteModal.show();
                });
            });
        }
    }

});