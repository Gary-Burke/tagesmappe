/* jshint esversion: 11 */

document.addEventListener("DOMContentLoaded", function () {

    // Portfolio notice (templates/includes/portfolio_notice.html): once per
    // browser session. Marked as seen when shown, so following its privacy
    // policy link doesn't show it again. Blocked storage: shown every time.
    const portfolioNotice = document.getElementById("portfolio-notice");
    const noticeKey = "tagesmappe-portfolio-notice";

    if (portfolioNotice && window.bootstrap) {
        let seen = false;
        try {
            seen = sessionStorage.getItem(noticeKey) === "1";
        } catch (error) {
            // Storage blocked (private mode, settings): show the notice
        }
        if (!seen) {
            bootstrap.Modal.getOrCreateInstance(portfolioNotice).show();
            try {
                sessionStorage.setItem(noticeKey, "1");
            } catch (error) {
                // Storage blocked: the notice shows again on the next page
            }
        }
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