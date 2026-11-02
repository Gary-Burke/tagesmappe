/* jshint esversion: 11 */
/* global flatpickr */

document.addEventListener("DOMContentLoaded", () => {
    const form = document.getElementById("expiry-notice-form");
    if (!form) return;

    // "Alle" checkbox: hidden in the HTML, so without JavaScript the
    // employees are ticked one by one. Ticking it ticks every employee,
    // clearing it clears them. It shows as ticked when every employee is,
    // and as mixed (indeterminate) when only some are.
    const selectAll = document.getElementById("select-all-employees");
    const selectAllWrapper = document.getElementById("select-all-wrapper");
    const boxes = [...form.querySelectorAll("input[name='employees']")];

    if (selectAll && selectAllWrapper && boxes.length) {
        const updateSelectAll = () => {
            const checkedCount = boxes.filter(box => box.checked).length;
            selectAll.checked = checkedCount === boxes.length;
            selectAll.indeterminate = checkedCount > 0 &&
                checkedCount < boxes.length;
        };

        selectAll.addEventListener("change", () => {
            boxes.forEach(box => {
                box.checked = selectAll.checked;
            });
            updateSelectAll();
        });
        boxes.forEach(box => box.addEventListener("change", updateSelectAll));

        selectAllWrapper.hidden = false;
        // Also for boxes ticked before, e.g. after a form error
        updateSelectAll();
    }

    // Same date picker as the leave request form: the input holds the ISO
    // date that is submitted, the visible input shows dd.mm.yyyy. The
    // allowed days come from the input's min/max (set by the form).
    const informedOn = document.getElementById("id_informed_on");
    if (informedOn && typeof flatpickr === "function") {
        flatpickr(informedOn, {
            dateFormat: "Y-m-d",
            altInput: true,
            altFormat: "d.m.Y",
            altInputClass: informedOn.className,
            allowInput: false,
            minDate: informedOn.min || null,
            maxDate: informedOn.max || null,
            onReady: (selectedDates, dateStr, instance) => {
                instance.altInput.placeholder = informedOn.dataset.placeholder || "";
            },
            locale: {
                firstDayOfWeek: 1
            }
        });
    }
});
