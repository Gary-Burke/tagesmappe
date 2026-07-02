/* jshint esversion: 11 */

document.addEventListener("DOMContentLoaded", function () {

    // seat_management includes
    const cancelModal = new bootstrap.Modal(document.getElementById("cancel-modal"));
    const cancelForm = document.getElementById("cancel-form");    

    if (cancelModal && cancelForm) {
        document.querySelectorAll(".remove-user").forEach(button => {
            button.addEventListener("click", function (e) {
                e.preventDefault();
                cancelForm.action = e.currentTarget.dataset.removeUrl;
                console.log(e.currentTarget.dataset.removeUrl);
                cancelModal.show();
            });
        });
    }


});