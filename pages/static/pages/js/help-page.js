/* jshint esversion: 11 */
document.addEventListener("DOMContentLoaded", function () {

    document.querySelectorAll(".faq-list button").forEach(function (button) {
        button.addEventListener("click", function () {
            const listItem = button.nextElementSibling;
            const arrow = button.querySelector(".arrow");

            listItem.classList.toggle("hidden");
            arrow.classList.toggle("rotated");

            button.setAttribute(
                "aria-expanded",
                !listItem.classList.contains("hidden")
            );
        });
    });
});