/* jshint esversion: 11 */

document.addEventListener("DOMContentLoaded", function () {

    // Load userprofile url dynamically bases on userprofile ID from template
    if (document.getElementById("userprofile-link")) {
        document.getElementById("userprofile-link").addEventListener("click", function (e) {
            e.preventDefault();
            const userprofileId = document.getElementById("userprofile-link").dataset.userId;
            window.location.href = `/profiles/userprofile/${userprofileId}`;
        });
    }

});