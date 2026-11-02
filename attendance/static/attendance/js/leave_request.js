/* jshint esversion: 11 */
/* global flatpickr */

document.addEventListener("DOMContentLoaded", function () {
    const dateStart = document.getElementById("id_date_start");
    const dateEnd = document.getElementById("id_date_end");
    if (!dateStart || !dateEnd) return;

    // The inputs hold ISO dates (what the form submits). The visible
    // alt input shows them as dd.mm.yyyy. The calendar's language comes
    // from static/js/flatpickr_locale.js. The format hint is kept in
    // data-placeholder (placeholder is invalid on type="date") and copied
    // to the visible alt input once it exists.
    function pickerOptions(input, extra = {}) {
        return {
            dateFormat: "Y-m-d",
            altInput: true,
            altFormat: "d.m.Y",
            altInputClass: input.className,
            allowInput: false,
            onReady: function (selectedDates, dateStr, instance) {
                instance.altInput.placeholder = input.dataset.placeholder || "";
            },
            locale: {
                firstDayOfWeek: 1
            },
            ...extra
        };
    }

    const endPicker = flatpickr(dateEnd, pickerOptions(dateEnd));

    flatpickr(dateStart, pickerOptions(dateStart, {
        onChange: function (selectedDates, dateStr) {
            // Pre-fill the end date for single-day requests.
            if (!dateEnd.value) {
                endPicker.setDate(dateStr, true);
            }
        }
    }));
});
