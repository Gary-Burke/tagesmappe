/* jshint esversion: 11 */

document.addEventListener("DOMContentLoaded", function () {

    // Load userprofile url dynamically bases on userprofile ID from template
    if (document.querySelector("[data-user-id]")) {

        document.querySelectorAll("[data-user-id]").forEach(element => {
            element.addEventListener("click", function (e) {
                e.preventDefault();
                const userprofileId = document.querySelector("[data-user-id]").dataset.userId;
                window.location.href = `/profiles/userprofile/${userprofileId}`;
            });
        });
    }
});