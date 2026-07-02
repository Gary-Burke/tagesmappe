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

    // Details includes template
    if (document.getElementById("business-details")) {
        const expireDiv = document.getElementById("div_id_rest_leave_expire");
        let country = document.getElementById("business-details-form");

        if (country) {
            country = country.dataset.country;
        }

        if (expireDiv && country === "DE") {
            expireDiv.classList.add("hidden");
        }

        const countrySelect = document.getElementById('id_country');

        if (country && countrySelect) {
            countrySelect.addEventListener('change', function () {
                country = this.value;
                expireDiv.classList.remove("hidden");

                if (country === "DE") {
                    expireDiv.classList.add("hidden");
                }

            });
        }

        const flags = document.getElementById("flag_id_country");
        if (flags) {
            if (!flags.classList.contains("flags")) {
                flags.classList.add("flags");
            }
        }
    }

});