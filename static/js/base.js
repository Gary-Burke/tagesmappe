/* jshint esversion: 11 */

document.addEventListener("DOMContentLoaded", function () {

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

    showNoticeModals();
});

// Notice modals (templates/includes/portfolio_notice.html and a page's
// "page-notice" modals, e.g. the test card on the checkout page). The
// portfolio notice shows once per browser session, a page notice on every
// visit. One at a time: a page notice follows the portfolio notice.
const PORTFOLIO_NOTICE_KEY = "portfolio_notice_seen";

function portfolioNoticeSeen() {
    try {
        return window.sessionStorage.getItem(PORTFOLIO_NOTICE_KEY) === "1";
    } catch {
        return false; // storage blocked: show it again
    }
}

function rememberPortfolioNotice() {
    try {
        window.sessionStorage.setItem(PORTFOLIO_NOTICE_KEY, "1");
    } catch {
        // storage blocked: the notice shows again on the next page
    }
}

function showNoticeModals() {
    if (!window.bootstrap) {
        return;
    }
    const notices = [];
    const portfolioNotice = document.getElementById("portfolio-notice");
    if (portfolioNotice && !portfolioNoticeSeen()) {
        // "hide", not "hidden": that one only fires after the fade-out,
        // too late if the visitor goes straight to another page
        portfolioNotice.addEventListener(
            "hide.bs.modal", rememberPortfolioNotice, { once: true });
        notices.push(portfolioNotice);
    }
    notices.push(...document.querySelectorAll(".modal.page-notice"));

    const showNext = () => {
        const notice = notices.shift();
        if (!notice) {
            return;
        }
        notice.addEventListener("hidden.bs.modal", showNext, { once: true });
        window.bootstrap.Modal.getOrCreateInstance(notice).show();
    };
    showNext();
}