/* jshint esversion: 11 */

document.addEventListener("DOMContentLoaded", function () {
    const cancelAccountButton = document.getElementById("cancel-account-button");
    const deleteModal = new bootstrap.Modal(document.getElementById("delete-modal"));

    if (cancelAccountButton) {
        cancelAccountButton.addEventListener("click", function () {
            deleteModal.show();
        });
    }

});