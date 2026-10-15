// attendance/leave_summary.js
/* jshint esversion: 11 */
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
    document.querySelectorAll("[data-id='remaining-days']").forEach(element => {
        let remainingDays = element.innerHTML;
        remainingDays = remainingDays.replace(",", ".");
        remainingDays = Number(remainingDays);

        if (remainingDays < 0) {
            element.classList.add("text-danger", "fw-semibold");
        } else if (remainingDays > 0) {
            element.classList.add("text-success", "fw-semibold");
        }
        
    });

});