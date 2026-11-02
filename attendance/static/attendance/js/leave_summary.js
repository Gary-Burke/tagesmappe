// attendance/leave_summary.js
/* jshint esversion: 11 */
/* global bootstrap, flatpickr */
document.addEventListener("DOMContentLoaded", function () {
    const cancelModal = new bootstrap.Modal(document.getElementById("cancel-modal"));
    const cancelForm = document.getElementById("cancel-form");

    document.querySelectorAll(".leave-cancel").forEach(button => {
        button.addEventListener("click", function (e) {
            e.preventDefault();
            cancelForm.action = e.currentTarget.dataset.cancelUrl;
            cancelModal.show();
        });
    });

    const fadeElements = document.querySelectorAll(".fade-element");
    const filterIcon = document.getElementById("filter-icon");

    filterIcon.addEventListener("click", () => {
        fadeElements.forEach(element => {
            element.classList.toggle("show");
        });

    });

    // Date filters: the inputs hold ISO dates (what the form submits), the
    // visible alt input shows dd.mm.yyyy. The calendar's language comes from
    // static/js/flatpickr_locale.js. Both filters are optional, so typing
    // is allowed to be able to clear them. The format hint lives in
    // data-placeholder (placeholder is invalid on type="date") and is copied
    // to the visible alt input once it exists.
    ["id_date_start", "id_date_end"].forEach(id => {
        const input = document.getElementById(id);
        if (!input) return;

        flatpickr(input, {
            dateFormat: "Y-m-d",
            altInput: true,
            altFormat: "d.m.Y",
            altInputClass: input.className,
            allowInput: true,
            locale: {
                firstDayOfWeek: 1
            },
            onReady: function (selectedDates, dateStr, instance) {
                instance.altInput.placeholder = input.dataset.placeholder || "";
            }
        });
    });

    // Change colour of Leave Remaining based on values
    function colourRemainingDays(root) {
        root.querySelectorAll("[data-id='remaining-days']").forEach(element => {
            let remainingDays = element.innerHTML;
            remainingDays = remainingDays.replace(",", ".");
            remainingDays = Number(remainingDays);

            if (remainingDays < 0) {
                element.classList.add("text-danger", "fw-semibold");
            } else if (remainingDays > 0) {
                element.classList.add("text-success", "fw-semibold");
            }
        });
    }

    colourRemainingDays(document);

    // Year navigation of the summary table: loads the chosen year's table
    // from data-partial-url and swaps it in, so the page neither reloads
    // nor jumps to the top. The list above keeps its own filters. Without
    // JavaScript, or if loading fails, the link reloads the page instead.
    const yearSummary = document.getElementById("leave-year-summary");

    async function showYear(link) {
        const pageUrl = new URL(link.href);
        pageUrl.hash = "";
        const partialUrl = new URL(yearSummary.dataset.partialUrl, window.location.origin);
        partialUrl.search = pageUrl.search;

        yearSummary.setAttribute("aria-busy", "true");
        try {
            const response = await fetch(partialUrl, {
                credentials: "same-origin",
                cache: "no-store",
            });
            if (!response.ok || response.redirected) {
                throw new Error(`Status ${response.status}`);
            }
            yearSummary.innerHTML = await response.text();
        } catch (error) {
            window.location.assign(link.href);
            return;
        } finally {
            yearSummary.removeAttribute("aria-busy");
        }

        colourRemainingDays(yearSummary);

        // A reload or bookmark keeps the year; the list's filters stay
        const year = pageUrl.searchParams.get("year");
        window.history.replaceState(null, "", pageUrl);
        document.querySelectorAll("[data-keeps-year]").forEach(element => {
            if (element.tagName === "INPUT") {
                element.value = year;
                return;
            }
            const url = new URL(element.href);
            url.searchParams.set("year", year);
            element.href = url;
        });

        // Keyboard users stay on the link they used. If it is hidden now
        // (no year after the last one), they go to the previous year's.
        const sameLink = link.id && document.getElementById(link.id);
        const isShown = element => element && !element.classList.contains("invisible");
        const focusLink = isShown(sameLink) ? sameLink : yearSummary.querySelector("#prev");
        if (focusLink) {
            focusLink.focus();
        }
    }

    if (yearSummary) {
        yearSummary.addEventListener("click", event => {
            const link = event.target.closest("a[data-year-link]");
            // Keep "open in new tab" and similar working
            if (!link || event.button !== 0 || event.ctrlKey || event.metaKey ||
                event.shiftKey || event.altKey) {
                return;
            }
            event.preventDefault();
            showYear(link);
        });
    }

});