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

    // Language switcher: put the chosen language in the form and submit it
    const languageForm = document.getElementById("language-form");

    if (languageForm) {
        languageForm.querySelectorAll("[data-language]").forEach(button => {
            button.addEventListener("click", () => {
                languageForm.elements.language.value = button.dataset.language;
                languageForm.submit();
            });
        });
    }

     // Scroll to top button function
    let mybutton = document.getElementById("scroll-top");

    window.onscroll = function () {
        scrollFunction();
    };

    function scrollFunction() {
        const threshold = window.innerHeight * 0.5;

        if (document.body.scrollTop > threshold || document.documentElement.scrollTop > threshold) {
            mybutton.style.display = "block";
        } else {
            mybutton.style.display = "none";
        }
    }

    function topFunction() {
        document.body.scrollTop = 0; // For Safari
        document.documentElement.scrollTop = 0; // For Chrome, Firefox, IE and Opera
    }

    mybutton.addEventListener("click", () => {
        topFunction();
    });
});