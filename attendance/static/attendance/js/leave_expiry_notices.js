/* jshint esversion: 11 */
/* global flatpickr */

document.addEventListener("DOMContentLoaded", () => {
    const form = document.getElementById("expiry-notice-form");
    if (!form) return;

    // "Alle auswählen": hidden in the HTML, so without JavaScript the
    // employees are ticked one by one. Selects all, or clears all once
    // every box is ticked.
    const selectAll = document.getElementById("select-all-employees");
    const boxes = [...form.querySelectorAll("input[name='employees']")];

    if (selectAll && boxes.length) {
        const allChecked = () => boxes.every(box => box.checked);

        const updateButton = () => {
            const checked = allChecked();
            selectAll.textContent = checked ?
                selectAll.dataset.labelNone :
                selectAll.dataset.labelAll;
            selectAll.setAttribute("aria-pressed", String(checked));
        };

        selectAll.addEventListener("change", () => {
            const check = !allChecked();
            boxes.forEach(box => {
                box.checked = check;
            });
            updateButton();
        });
        boxes.forEach(box => box.addEventListener("change", updateButton));

        selectAll.hidden = false;
        updateButton();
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
